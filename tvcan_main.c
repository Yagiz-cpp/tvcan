// SPDX-License-Identifier: GPL-2.0
/*
 * tvcan - virtual CAN interfaces that imitate the timing of a real bus
 *
 * All tvcan interfaces are nodes on one shared bus. Only one frame is on the
 * wire at a time, for as long as it would occupy a real bus. Then the other
 * nodes receive it, and the waiting frame with the highest priority is next.
 * The structure follows the in-tree vcan and vxcan drivers.
 */
#include <linux/can.h>
#include <linux/can/can-ml.h>
#include <linux/can/dev.h>
#include <linux/can/skb.h>
#include <linux/ethtool.h>
#include <linux/hrtimer.h>
#include <linux/if_arp.h>
#include <linux/list.h>
#include <linux/math64.h>
#include <linux/module.h>
#include <linux/netdevice.h>
#include <linux/skbuff.h>
#include <linux/spinlock.h>
#include <linux/sysfs.h>
#include <net/net_namespace.h>
#include <net/rtnetlink.h>

#include "frame_bits.h"

#define MAX_WAITING 32		/* frames waiting inside one interface */
#define TX_QUEUE_LEN 10		/* further frames kept by the kernel */

static unsigned int bitrate = 500000;
module_param(bitrate, uint, 0444);
MODULE_PARM_DESC(bitrate, "Bus speed in bit/s, 10000 to 1000000 (default 500000)");

/* Private data of one interface, that is, one node on the bus. */
struct tvcan_node {
	struct can_ml_priv can_ml;	/* receiver lists used by the CAN core */
	struct net_device *dev;

	/* protected by tvcan_bus.lock */
	bool running;			/* up, and in tvcan_bus.nodes */
	struct list_head list;
	struct sk_buff_head waiting;	/* frames in arrival order */
};

/* The wire shared by all nodes. */
static struct {
	spinlock_t lock;		/* protects the bus and its nodes */
	struct list_head nodes;		/* the nodes that are up */
	struct sk_buff *on_wire;	/* frame being sent, NULL if idle */
	struct tvcan_node *sender;	/* its sender, NULL if turned off */
	ktime_t wire_end;		/* when that frame ends */
	u64 busy_ns;			/* duration of all frames so far */
	struct hrtimer timer;		/* fires at wire_end */
} tvcan_bus = {
	/* ready before tvcan_init(), because busy_ns can be read earlier */
	.lock = __SPIN_LOCK_UNLOCKED(tvcan_bus.lock),
	.nodes = LIST_HEAD_INIT(tvcan_bus.nodes),
};

/*
 * Reading /sys/module/tvcan/parameters/busy_ns: how long has the bus been busy
 * since the module was loaded? Read it twice to get the load in between.
 */
static int tvcan_busy_get(char *buffer, const struct kernel_param *kp)
{
	s64 remaining;
	u64 busy;

	spin_lock_bh(&tvcan_bus.lock);
	busy = tvcan_bus.busy_ns;
	/* a frame is added when it starts: leave out what is still to come */
	remaining = ktime_to_ns(ktime_sub(tvcan_bus.wire_end, ktime_get()));
	if (remaining > 0)
		busy -= remaining;
	spin_unlock_bh(&tvcan_bus.lock);

	return sysfs_emit(buffer, "%llu\n", busy);
}

/* "insmod tvcan.ko busy_ns=1" ends up here. */
static int tvcan_busy_set(const char *val, const struct kernel_param *kp)
{
	return -EPERM;
}

static const struct kernel_param_ops tvcan_busy_ops = {
	.get = tvcan_busy_get,
	.set = tvcan_busy_set,
};
module_param_cb(busy_ns, &tvcan_busy_ops, NULL, 0444);
MODULE_PARM_DESC(busy_ns, "Total time the bus was busy, in ns (read only)");

/* Our notes on a waiting frame, kept inside its skb. */
struct tvcan_cb {
	ktime_t queued;			/* when it reached this driver */
	u32 duration_ns;
	u32 key;			/* the lowest one wins arbitration */
};

static struct tvcan_cb *tvcan_cb(struct sk_buff *skb)
{
	BUILD_BUG_ON(sizeof(struct tvcan_cb) > sizeof(skb->cb));
	return (struct tvcan_cb *)skb->cb;
}

/* When could the next frame start? KTIME_MAX if no frame is waiting. */
static ktime_t tvcan_next_start(void)
{
	ktime_t first = KTIME_MAX;
	struct tvcan_node *node;

	list_for_each_entry(node, &tvcan_bus.nodes, list) {
		struct sk_buff *oldest = skb_peek(&node->waiting);

		if (oldest && ktime_before(tvcan_cb(oldest)->queued, first))
			first = tvcan_cb(oldest)->queued;
	}

	/* a frame that came during the last one has to wait for its end */
	if (ktime_before(first, tvcan_bus.wire_end))
		return tvcan_bus.wire_end;
	return first;
}

/* Arbitration: put the waiting frame with the lowest key on the wire. */
static void tvcan_start_next(void)
{
	ktime_t start = tvcan_next_start();
	struct tvcan_node *node, *best_node = NULL;
	struct sk_buff *skb, *best = NULL;

	list_for_each_entry(node, &tvcan_bus.nodes, list) {
		skb_queue_walk(&node->waiting, skb) {
			/* came too late for this round, like all after it */
			if (ktime_after(tvcan_cb(skb)->queued, start))
				break;
			/* "<": on a tie the older frame of a node stays */
			if (!best || tvcan_cb(skb)->key < tvcan_cb(best)->key) {
				best = skb;
				best_node = node;
			}
		}
	}

	tvcan_bus.on_wire = best;
	tvcan_bus.sender = best_node;
	if (!best)
		return;

	__skb_unlink(best, &best_node->waiting);
	netif_wake_queue(best_node->dev);	/* there is room again */
	tvcan_bus.wire_end = ktime_add_ns(start, tvcan_cb(best)->duration_ns);
	tvcan_bus.busy_ns += tvcan_cb(best)->duration_ns;
}

/* Hand a frame to the programs listening on `dev`. */
static int tvcan_receive(struct sk_buff *skb, struct net_device *dev)
{
	skb->pkt_type = PACKET_BROADCAST;
	skb->ip_summed = CHECKSUM_UNNECESSARY;
	skb->dev = dev;
	return netif_rx(skb);
}

/* The last bit is sent: every other node receives the frame. */
static void tvcan_finish(struct sk_buff *skb, struct tvcan_node *sender)
{
	unsigned int len = can_skb_get_data_len(skb);
	struct tvcan_node *node;

	/* the sender was turned off in the middle of the frame */
	if (!sender) {
		kfree_skb(skb);
		return;
	}

	DEV_STATS_INC(sender->dev, tx_packets);
	DEV_STATS_ADD(sender->dev, tx_bytes, len);
	skb_tx_timestamp(skb);

	list_for_each_entry(node, &tvcan_bus.nodes, list) {
		struct sk_buff *copy;

		if (node == sender)
			continue;

		copy = skb_clone(skb, GFP_ATOMIC);
		if (!copy) {
			DEV_STATS_INC(node->dev, rx_dropped);
			continue;
		}
		if (tvcan_receive(copy, node->dev) == NET_RX_SUCCESS) {
			DEV_STATS_INC(node->dev, rx_packets);
			DEV_STATS_ADD(node->dev, rx_bytes, len);
		}
	}

	/* the sender does not want an echo: we are done with the frame */
	if (skb->pkt_type != PACKET_LOOPBACK) {
		consume_skb(skb);
		return;
	}

	/* replaces the skb; on failure the old one is already freed */
	skb = can_create_echo_skb(skb);
	if (skb)
		tvcan_receive(skb, sender->dev);
}

/* Runs when the frame on the wire ends. */
static enum hrtimer_restart tvcan_timer(struct hrtimer *timer)
{
	enum hrtimer_restart restart = HRTIMER_NORESTART;

	spin_lock_bh(&tvcan_bus.lock);
	tvcan_finish(tvcan_bus.on_wire, tvcan_bus.sender);
	tvcan_start_next();
	if (tvcan_bus.on_wire) {
		hrtimer_set_expires(timer, tvcan_bus.wire_end);
		restart = HRTIMER_RESTART;
	}
	spin_unlock_bh(&tvcan_bus.lock);
	return restart;
}

/* The kernel calls this for every frame sent on a tvcan interface. */
static netdev_tx_t tvcan_xmit(struct sk_buff *skb, struct net_device *dev)
{
	struct tvcan_node *node = netdev_priv(dev);
	const struct can_frame *frame;
	u64 bits;

	/* can_dropped_invalid_skb() also lets CAN FD and CAN XL through */
	if (skb->protocol != htons(ETH_P_CAN))
		goto drop;

	/* frees the skb if the frame is malformed */
	if (can_dropped_invalid_skb(dev, skb))
		return NETDEV_TX_OK;

	/* error messages are not frames and have no duration */
	frame = (struct can_frame *)skb->data;
	bits = frame_bits(frame);
	if (bits == 0)
		goto drop;

	tvcan_cb(skb)->duration_ns = div_u64(bits * NSEC_PER_SEC, bitrate);
	tvcan_cb(skb)->key = arbitration_key(frame);

	spin_lock_bh(&tvcan_bus.lock);
	if (!node->running) {
		spin_unlock_bh(&tvcan_bus.lock);
		goto drop;
	}
	tvcan_cb(skb)->queued = ktime_get();
	__skb_queue_tail(&node->waiting, skb);
	/* full: the kernel keeps further frames until one of ours is sent */
	if (skb_queue_len(&node->waiting) >= MAX_WAITING)
		netif_stop_queue(dev);
	if (!tvcan_bus.on_wire) {
		tvcan_start_next();
		hrtimer_start(&tvcan_bus.timer, tvcan_bus.wire_end,
			      HRTIMER_MODE_ABS_SOFT);
	}
	spin_unlock_bh(&tvcan_bus.lock);
	return NETDEV_TX_OK;

drop:
	kfree_skb(skb);
	DEV_STATS_INC(dev, tx_dropped);
	return NETDEV_TX_OK;
}

/*
 * Called when an interface is created. Any user can create interfaces in a
 * network namespace of their own, but must not reach our bus that way. The
 * administrator can still move an existing interface into a namespace.
 */
static int tvcan_dev_init(struct net_device *dev)
{
	return net_eq(dev_net(dev), &init_net) ? 0 : -EPERM;
}

/* "ip link set tvcan0 up": join the bus. */
static int tvcan_open(struct net_device *dev)
{
	struct tvcan_node *node = netdev_priv(dev);

	spin_lock_bh(&tvcan_bus.lock);
	node->running = true;
	list_add_tail(&node->list, &tvcan_bus.nodes);
	spin_unlock_bh(&tvcan_bus.lock);

	netif_start_queue(dev);
	return 0;
}

/* "ip link set tvcan0 down": leave the bus, throw away unsent frames. */
static int tvcan_stop(struct net_device *dev)
{
	struct tvcan_node *node = netdev_priv(dev);

	netif_stop_queue(dev);

	spin_lock_bh(&tvcan_bus.lock);
	node->running = false;
	list_del(&node->list);

	/* the bus stays busy until the broken frame would have ended */
	if (tvcan_bus.sender == node) {
		tvcan_bus.sender = NULL;
		tvcan_bus.on_wire->dev = NULL;	/* it may be deleted soon */
		DEV_STATS_INC(dev, tx_dropped);
	}
	DEV_STATS_ADD(dev, tx_dropped, skb_queue_len(&node->waiting));
	__skb_queue_purge(&node->waiting);
	spin_unlock_bh(&tvcan_bus.lock);
	return 0;
}

static const struct net_device_ops tvcan_netdev_ops = {
	.ndo_init = tvcan_dev_init,
	.ndo_open = tvcan_open,
	.ndo_stop = tvcan_stop,
	.ndo_start_xmit = tvcan_xmit,
};

/* Tells programs that sent frames can get a software timestamp. */
static const struct ethtool_ops tvcan_ethtool_ops = {
	.get_ts_info = ethtool_op_get_ts_info,
};

/* Fill in a new interface before it is registered. */
static void tvcan_setup(struct net_device *dev)
{
	struct tvcan_node *node = netdev_priv(dev);

	dev->type = ARPHRD_CAN;
	dev->mtu = CAN_MTU;		/* classical CAN only, no CAN FD */
	dev->min_mtu = CAN_MTU;
	dev->max_mtu = CAN_MTU;
	dev->tx_queue_len = TX_QUEUE_LEN;
	/*
	 * IFF_ECHO: we echo sent frames ourselves. Without it the CAN core
	 * would do that at once, and our delay would have no effect.
	 */
	dev->flags = IFF_NOARP | IFF_ECHO;
	dev->netdev_ops = &tvcan_netdev_ops;
	dev->ethtool_ops = &tvcan_ethtool_ops;
	dev->needs_free_netdev = true;

	node->dev = dev;
	__skb_queue_head_init(&node->waiting);

	can_set_ml_priv(dev, &node->can_ml);
#ifdef CAN_CAP_CC			/* newer kernels ask what we support */
	can_set_cap(dev, CAN_CAP_CC);
#endif
}

/* Makes "ip link add type tvcan" work. */
static struct rtnl_link_ops tvcan_link_ops = {
	.kind = "tvcan",
	.priv_size = sizeof(struct tvcan_node),
	.setup = tvcan_setup,
};

static int __init tvcan_init(void)
{
	if (bitrate < 10000 || bitrate > 1000000) {
		pr_err("tvcan: bitrate must be between 10000 and 1000000\n");
		return -EINVAL;
	}

	hrtimer_setup(&tvcan_bus.timer, tvcan_timer, CLOCK_MONOTONIC,
		      HRTIMER_MODE_ABS_SOFT);
	return rtnl_link_register(&tvcan_link_ops);
}

static void __exit tvcan_exit(void)
{
	/* also deletes the interfaces that still exist */
	rtnl_link_unregister(&tvcan_link_ops);

	/* a broken frame may still be on the wire; nobody can add more */
	hrtimer_cancel(&tvcan_bus.timer);
	kfree_skb(tvcan_bus.on_wire);
}

module_init(tvcan_init);
module_exit(tvcan_exit);

MODULE_DESCRIPTION("Virtual CAN bus with realistic timing");
MODULE_LICENSE("GPL");
MODULE_ALIAS_RTNL_LINK("tvcan");
