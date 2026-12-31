# Architecture

How the kernel code works, for people and agents who need to change it. The
[README](../README.md) explains the ideas (a shared bus, arbitration, bus load)
and how to use the module; this document is about the code in
[`tvcan_main.c`](../tvcan_main.c) and [`frame_bits.c`](../frame_bits.c). It
assumes some SocketCAN and kernel-driver background; the module is modelled on
the in-tree `vcan` and `vxcan` drivers.

## The pieces

`tvcan` is an `rtnl_link` driver: `ip link add type tvcan` creates a CAN
`net_device`. Every interface is one node on a single bus shared by all of them.

| Struct | Where | Role |
|---|---|---|
| `tvcan_node` | one per interface (`netdev_priv`) | the node: its `net_device`, whether it is `running`, its place in the bus list, and its `waiting` queue of frames in arrival order |
| `tvcan_bus` | one global | the wire: the list of running nodes, the frame `on_wire` and its `sender`, `wire_end` (when it finishes), `busy_ns`, and the `hrtimer` |
| `tvcan_cb` | inside each `skb->cb` | per-frame notes: when it was `queued`, its `duration_ns`, and its arbitration `key` |

There is exactly one bus, so moving an interface into another network namespace
would still reach it; `tvcan_dev_init` therefore refuses any interface created
outside the initial namespace (`-EPERM`).

## Locking

One spinlock, `tvcan_bus.lock`, protects the bus and every node's `running` flag
and `waiting` queue. The hrtimer is armed in **soft** mode
(`HRTIMER_MODE_ABS_SOFT`), so its callback runs in a context where the same
`spin_lock_bh` is correct. Any code that reads or changes the bus or a `waiting`
queue takes this lock; there is no finer-grained locking to reason about.

## A frame's life

1. **`tvcan_xmit`** runs for every frame sent on an interface. It rejects
   non-CAN and malformed frames (and CAN FD/XL, which have no classical
   duration). It computes `duration_ns` from `frame_bits` and the `bitrate`, and
   the arbitration `key` from `arbitration_key`. Under the lock it stamps the
   frame's `queued` time, appends it to the node's `waiting` queue, and — if the
   wire is idle — starts arbitration and arms the timer. If the queue reaches
   `MAX_WAITING` (32) it calls `netif_stop_queue`, so the kernel holds back
   further frames (up to `TX_QUEUE_LEN`, 10) until one is sent.

2. **`tvcan_start_next`** is the arbitration. `tvcan_next_start` finds the
   earliest `queued` time among the heads of all nodes' queues; if that is before
   the current `wire_end`, the next frame can only begin at `wire_end` (a frame
   that arrived mid-transmission waits for the wire). Then, among all frames that
   were queued **at or before** that start time, it puts the one with the lowest
   `key` on the wire, unlinks it, wakes that node's queue, and sets `wire_end =
   start + duration` and adds the duration to `busy_ns`. On a tie the older frame
   of a node wins (strict `<`).

3. **`tvcan_timer`** fires at `wire_end`. Under the lock it calls `tvcan_finish`
   for the frame that just ended, then `tvcan_start_next`; if another frame is
   now on the wire it re-arms itself for the new `wire_end`.

4. **`tvcan_finish`** delivers the finished frame: it clones the `skb` to every
   node except the sender and hands each to `netif_rx`, updates the sender's TX
   and each receiver's RX stats, and handles the sender's own echo (see below).
   If the sender was turned off mid-frame (`sender == NULL`) the frame is just
   freed.

So delivery happens at the *end* of the frame's time on the wire — after its
duration and the 3-bit gap — not when it was handed in. That delay is the whole
point of the module.

## Echo and loopback

The device sets `IFF_ECHO`, which tells the CAN core **not** to loop a sent frame
back immediately; `tvcan` does it, so the sender also sees the frame only after
the realistic delay. In `tvcan_finish`, a frame marked `PACKET_LOOPBACK` (the
sender asked for an echo) is turned into an echo skb with `can_create_echo_skb`
and delivered to the sender too; otherwise it is consumed.

## Timing

`duration_ns = frame_bits(frame) * NSEC_PER_SEC / bitrate`.
[`frame_bits.c`](../frame_bits.c) builds the frame bit by bit in wire order —
start bit, identifier (11 bits, or 29 for extended), control bits, DLC, data,
and a CRC-15 computed over those bits — then returns that count plus the inserted
**stuff bits** (one opposite bit after any five equal bits), the 10 tail bits
(CRC delimiter, ACK slot and delimiter, 7-bit end of frame) and the 3-bit
interframe gap. The gap is counted as busy, so a back-to-back bus reaches 100 %.
`arbitration_key` lays the same arbitration bits (ID, RTR, IDE) out as one number
in wire order; a dominant `0` bit wins, so the **lowest** number wins the bus.

`busy_ns` is the sum of the durations of all frames, added when a frame *starts*.
Reading `/sys/module/tvcan/parameters/busy_ns` (`tvcan_busy_get`) subtracts the
part of the frame on the wire that has not elapsed yet, so the figure never runs
ahead of real time. The parameter is read-only; writing it returns `-EPERM`.

## Up, down, load, unload

- **`tvcan_open`** (`ip link set up`): mark the node `running` and add it to the
  bus; start its TX queue.
- **`tvcan_stop`** (`ip link set down`): leave the bus and purge the node's
  `waiting` frames (counted as `tx_dropped`). If this node's frame is currently
  on the wire, the bus stays busy until that frame *would* have ended, but the
  `sender` is cleared and the skb's `dev` is set to `NULL` so `tvcan_finish` just
  drops it (the interface may be deleted meanwhile).
- **`tvcan_init`**: validate `bitrate` (10000–1000000), set up the hrtimer,
  register the link type.
- **`tvcan_exit`**: unregister the link type (which deletes remaining
  interfaces), cancel the timer, and free any frame still on the wire.

## Limits

The timing is only as good as the kernel's timers (measured jitter is in the
README's *Limits*); there are no acknowledgements or bus errors; there is a
single bus; an interface sorts up to 32 waiting frames by ID. See the README for
the full list and the measured numbers. Do not state timing precision that was
not measured.
