// SPDX-License-Identifier: GPL-2.0
/*
 * tvcan - virtual CAN interfaces that imitate the timing of a real bus
 *
 * Stage 2: a sent frame occupies the interface for as long as it would occupy
 * a real bus. Then it is echoed to the programs listening on the same
 * interface. The interfaces are not connected to each other yet.
 * The structure follows the in-tree vcan driver.
 */
#include <linux/can.h>
#include <linux/can/can-ml.h>
#include <linux/can/dev.h>
#include <linux/can/skb.h>
#include <linux/ethtool.h>
#include <linux/hrtimer.h>
#include <linux/if_arp.h>
#include <linux/math64.h>
#include <linux/module.h>
#include <linux/netdevice.h>
#include <linux/skbuff.h>
#include <linux/spinlock.h>
#include <net/rtnetlink.h>

#include "frame_bits.h"

#define MAX_WAITING 32		/* frames waiting inside one interface */
#define TX_QUEUE_LEN 10		/* further frames kept by the kernel */

static unsigned int bitrate = 500000;
module_param(bitrate, uint, 0444);
MODULE_PARM_DESC(bitrate, "Bus speed in bit/s, 10000 to 1000000 (default 500000)");

/* Private data of one interface. */
struct tvcan_priv {
	struct can_ml_priv can_ml;	/* receiver lists used by the CAN core */
	struct net_device *dev;

	spinlock_t lock;		/* protects the fields below */
	bool running;			/* the interface is up */
	struct sk_buff_head waiting;	/* frames in arrival order */
	struct sk_buff *on_wire;	/* frame being sent, NULL if idle */
	ktime_t wire_end;		/* when that frame ends */
	struct hrtimer timer;		/* fires at wire_end */
};

/* Take the next waiting frame, if any, and put it on the wire at `start`. */
static void tvcan_start_next(struct tvcan_priv *priv, ktime_t start)
{
	struct sk_buff *skb = __skb_dequeue(&priv->waiting);
	u64 bits;

	priv->on_wire = skb;
	if (!skb)
		return;

	bits = frame_bits((struct can_frame *)skb->data);
	priv->wire_end = ktime_add_ns(start, div_u64(bits * NSEC_PER_SEC, bitrate));
}

/* The last bit is sent: count the frame and echo it to the listeners. */
static void tvcan_finish(struct net_device *dev, struct sk_buff *skb)
{
	DEV_STATS_INC(dev, tx_packets);
	DEV_STATS_ADD(dev, tx_bytes, can_skb_get_data_len(skb));
	skb_tx_timestamp(skb);

	/* the sender does not want an echo: we are done with the frame */
	if (skb->pkt_type != PACKET_LOOPBACK) {
		consume_skb(skb);
		return;
	}

	/* replaces the skb; on failure the old one is already freed */
	skb = can_create_echo_skb(skb);
	if (!skb)
		return;

	skb->pkt_type = PACKET_BROADCAST;
	skb->ip_summed = CHECKSUM_UNNECESSARY;
	skb->dev = dev;
	netif_rx(skb);
}

/* Runs when the frame on the wire ends. */
static enum hrtimer_restart tvcan_timer(struct hrtimer *timer)
{
	struct tvcan_priv *priv = container_of(timer, struct tvcan_priv, timer);
	enum hrtimer_restart restart = HRTIMER_NORESTART;
	struct sk_buff *done;

	spin_lock_bh(&priv->lock);
	done = priv->on_wire;
	/*
	 * The timer always fires a little late. Starting the next frame at
	 * the calculated end, not now, keeps these delays from adding up.
	 */
	tvcan_start_next(priv, priv->wire_end);
	if (priv->on_wire) {
		hrtimer_set_expires(timer, priv->wire_end);
		restart = HRTIMER_RESTART;
	}
	netif_wake_queue(priv->dev);	/* there is room for a frame again */
	spin_unlock_bh(&priv->lock);

	tvcan_finish(priv->dev, done);
	return restart;
}

/* The kernel calls this for every frame sent on a tvcan interface. */
static netdev_tx_t tvcan_xmit(struct sk_buff *skb, struct net_device *dev)
{
	struct tvcan_priv *priv = netdev_priv(dev);

	/* can_dropped_invalid_skb() also lets CAN FD and CAN XL through */
	if (skb->protocol != htons(ETH_P_CAN))
		goto drop;

	/* frees the skb if the frame is malformed */
	if (can_dropped_invalid_skb(dev, skb))
		return NETDEV_TX_OK;

	/* error messages are not frames and have no duration */
	if (frame_bits((struct can_frame *)skb->data) == 0)
		goto drop;

	spin_lock_bh(&priv->lock);
	if (!priv->running) {
		spin_unlock_bh(&priv->lock);
		goto drop;
	}
	__skb_queue_tail(&priv->waiting, skb);
	if (!priv->on_wire) {
		tvcan_start_next(priv, ktime_get());
		hrtimer_start(&priv->timer, priv->wire_end, HRTIMER_MODE_ABS_SOFT);
	}
	/* full: the kernel keeps further frames until the timer wakes us */
	if (skb_queue_len(&priv->waiting) >= MAX_WAITING)
		netif_stop_queue(dev);
	spin_unlock_bh(&priv->lock);
	return NETDEV_TX_OK;

drop:
	kfree_skb(skb);
	DEV_STATS_INC(dev, tx_dropped);
	return NETDEV_TX_OK;
}

/* "ip link set tvcan0 up" */
static int tvcan_open(struct net_device *dev)
{
	struct tvcan_priv *priv = netdev_priv(dev);

	spin_lock_bh(&priv->lock);
	priv->running = true;
	spin_unlock_bh(&priv->lock);

	netif_start_queue(dev);
	return 0;
}

/* "ip link set tvcan0 down": throw away the frames that are not sent yet. */
static int tvcan_stop(struct net_device *dev)
{
	struct tvcan_priv *priv = netdev_priv(dev);

	netif_stop_queue(dev);

	/* from here on tvcan_xmit() cannot start the timer again */
	spin_lock_bh(&priv->lock);
	priv->running = false;
	spin_unlock_bh(&priv->lock);

	/* also waits until a running tvcan_timer() has finished */
	hrtimer_cancel(&priv->timer);

	if (priv->on_wire) {
		__skb_queue_tail(&priv->waiting, priv->on_wire);
		priv->on_wire = NULL;
	}
	DEV_STATS_ADD(dev, tx_dropped, skb_queue_len(&priv->waiting));
	__skb_queue_purge(&priv->waiting);
	return 0;
}

static const struct net_device_ops tvcan_netdev_ops = {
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
	struct tvcan_priv *priv = netdev_priv(dev);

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

	priv->dev = dev;
	spin_lock_init(&priv->lock);
	__skb_queue_head_init(&priv->waiting);
	hrtimer_setup(&priv->timer, tvcan_timer, CLOCK_MONOTONIC,
		      HRTIMER_MODE_ABS_SOFT);

	can_set_ml_priv(dev, &priv->can_ml);
#ifdef CAN_CAP_CC			/* newer kernels ask what we support */
	can_set_cap(dev, CAN_CAP_CC);
#endif
}

/* Makes "ip link add type tvcan" work. */
static struct rtnl_link_ops tvcan_link_ops = {
	.kind = "tvcan",
	.priv_size = sizeof(struct tvcan_priv),
	.setup = tvcan_setup,
};

static int __init tvcan_init(void)
{
	if (bitrate < 10000 || bitrate > 1000000) {
		pr_err("tvcan: bitrate must be between 10000 and 1000000\n");
		return -EINVAL;
	}
	return rtnl_link_register(&tvcan_link_ops);
}

static void __exit tvcan_exit(void)
{
	/* also deletes the interfaces that still exist */
	rtnl_link_unregister(&tvcan_link_ops);
}

module_init(tvcan_init);
module_exit(tvcan_exit);

MODULE_DESCRIPTION("Virtual CAN bus with realistic timing");
MODULE_LICENSE("GPL");
MODULE_ALIAS_RTNL_LINK("tvcan");
