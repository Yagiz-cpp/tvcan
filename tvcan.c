// SPDX-License-Identifier: GPL-2.0
/*
 * tvcan - virtual CAN interfaces that will imitate the timing of a real bus
 *
 * Stage 1: no timing yet. A sent frame is echoed immediately to the programs
 * listening on the same interface, and the interfaces are not connected to
 * each other. The structure follows the in-tree vcan driver.
 */
#include <linux/can.h>
#include <linux/can/can-ml.h>
#include <linux/can/dev.h>
#include <linux/can/skb.h>
#include <linux/ethtool.h>
#include <linux/if_arp.h>
#include <linux/module.h>
#include <linux/netdevice.h>
#include <net/rtnetlink.h>

/* Private data of one interface. */
struct tvcan_priv {
	struct can_ml_priv can_ml;	/* receiver lists used by the CAN core */
};

/* The kernel calls this for every frame sent on a tvcan interface. */
static netdev_tx_t tvcan_xmit(struct sk_buff *skb, struct net_device *dev)
{
	/* the check below also lets CAN FD and CAN XL frames through */
	if (skb->protocol != htons(ETH_P_CAN)) {
		kfree_skb(skb);
		DEV_STATS_INC(dev, tx_dropped);
		return NETDEV_TX_OK;
	}

	/* frees the skb if the frame is malformed */
	if (can_dropped_invalid_skb(dev, skb))
		return NETDEV_TX_OK;

	DEV_STATS_INC(dev, tx_packets);
	DEV_STATS_ADD(dev, tx_bytes, can_skb_get_data_len(skb));
	skb_tx_timestamp(skb);

	/* the sender does not want an echo: we are done with the frame */
	if (skb->pkt_type != PACKET_LOOPBACK) {
		consume_skb(skb);
		return NETDEV_TX_OK;
	}

	/* replaces the skb; on failure the old one is already freed */
	skb = can_create_echo_skb(skb);
	if (!skb)
		return NETDEV_TX_OK;

	/* hand the frame to the programs listening on this interface */
	skb->pkt_type = PACKET_BROADCAST;
	skb->ip_summed = CHECKSUM_UNNECESSARY;
	skb->dev = dev;
	netif_rx(skb);
	return NETDEV_TX_OK;
}

static const struct net_device_ops tvcan_netdev_ops = {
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
	/*
	 * IFF_ECHO: we echo sent frames ourselves. Without it the CAN core
	 * would do that at once, and a later delay would have no effect.
	 */
	dev->flags = IFF_NOARP | IFF_ECHO;
	dev->netdev_ops = &tvcan_netdev_ops;
	dev->ethtool_ops = &tvcan_ethtool_ops;
	dev->needs_free_netdev = true;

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
