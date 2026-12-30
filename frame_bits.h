/* SPDX-License-Identifier: GPL-2.0 */
#ifndef FRAME_BITS_H
#define FRAME_BITS_H

#include <linux/can.h>

/*
 * Number of bit times a classical CAN frame occupies the bus, including
 * stuff bits and the 3-bit gap that follows it. Returns 0 if invalid.
 */
unsigned int frame_bits(const struct can_frame *frame);

/*
 * The bits that decide arbitration, in wire order, as one number.
 * A 0 bit wins on the wire, so the smallest number wins the bus.
 */
__u32 arbitration_key(const struct can_frame *frame);

#endif
