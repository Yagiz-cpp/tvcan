// SPDX-License-Identifier: GPL-2.0
#include "frame_bits.h"

/* Longest stuffed part: 29-bit identifier, 8 data bytes, before stuffing */
#define MAX_RAW_BITS 118

/* CRC delimiter (1), ACK slot (1), ACK delimiter (1), end of frame (7) */
#define TAIL_BITS 10

/* Mandatory idle gap between two frames */
#define INTERFRAME_BITS 3

#define CRC15_POLY 0x4599

/* The frame as it goes on the wire, one bit per array element */
struct bit_buffer {
	__u8 bit[MAX_RAW_BITS];
	unsigned int count;
};

/* Append the lowest `width` bits of `value`, most significant bit first. */
static void push_bits(struct bit_buffer *buf, __u32 value, unsigned int width)
{
	while (width > 0) {
		width--;
		buf->bit[buf->count] = (value >> width) & 1;
		buf->count++;
	}
}

/* CRC-15 over every bit collected so far. */
static __u16 crc15(const struct bit_buffer *buf)
{
	__u16 crc = 0;

	for (unsigned int i = 0; i < buf->count; i++) {
		unsigned int top = (crc >> 14) & 1;

		crc = (crc << 1) & 0x7fff;
		if (buf->bit[i] != top)
			crc ^= CRC15_POLY;
	}
	return crc;
}

/* After five equal bits the sender inserts one opposite bit. */
static unsigned int count_stuff_bits(const struct bit_buffer *buf)
{
	unsigned int stuffed = 0;
	unsigned int run = 0;
	__u8 last = 2; /* neither 0 nor 1: no previous bit yet */

	for (unsigned int i = 0; i < buf->count; i++) {
		if (buf->bit[i] == last) {
			run++;
		} else {
			last = buf->bit[i];
			run = 1;
		}

		if (run == 5) {
			stuffed++;
			/* the inserted bit starts a new run itself */
			last = !last;
			run = 1;
		}
	}
	return stuffed;
}

unsigned int frame_bits(const struct can_frame *frame)
{
	struct bit_buffer buf = { .count = 0 };
	unsigned int remote = !!(frame->can_id & CAN_RTR_FLAG);

	if (frame->len > CAN_MAX_DLEN || (frame->can_id & CAN_ERR_FLAG))
		return 0;

	push_bits(&buf, 0, 1);				/* start of frame */

	if (frame->can_id & CAN_EFF_FLAG) {
		__u32 id = frame->can_id & CAN_EFF_MASK;

		push_bits(&buf, id >> 18, 11);		/* upper 11 ID bits */
		push_bits(&buf, 1, 1);			/* SRR */
		push_bits(&buf, 1, 1);			/* IDE: extended */
		push_bits(&buf, id & 0x3ffff, 18);	/* lower 18 ID bits */
		push_bits(&buf, remote, 1);		/* RTR */
		push_bits(&buf, 0, 2);			/* r1, r0 */
	} else {
		push_bits(&buf, frame->can_id & CAN_SFF_MASK, 11);
		push_bits(&buf, remote, 1);		/* RTR */
		push_bits(&buf, 0, 1);			/* IDE: standard */
		push_bits(&buf, 0, 1);			/* r0 */
	}

	push_bits(&buf, frame->len, 4);			/* DLC */

	/* a remote frame announces a length but carries no data */
	if (!remote) {
		for (unsigned int i = 0; i < frame->len; i++)
			push_bits(&buf, frame->data[i], 8);
	}

	push_bits(&buf, crc15(&buf), 15);

	return buf.count + count_stuff_bits(&buf) + TAIL_BITS + INTERFRAME_BITS;
}

__u32 arbitration_key(const struct can_frame *frame)
{
	__u32 remote = !!(frame->can_id & CAN_RTR_FLAG);

	if (frame->can_id & CAN_EFF_FLAG) {
		__u32 id = frame->can_id & CAN_EFF_MASK;

		return (id >> 18) << 21 |	/* upper 11 ID bits */
		       1U << 20 |		/* SRR */
		       1U << 19 |		/* IDE: extended */
		       (id & 0x3ffff) << 1 |	/* lower 18 ID bits */
		       remote;			/* RTR */
	}

	/* IDE (bit 19) stays 0 for a standard frame */
	return (frame->can_id & CAN_SFF_MASK) << 21 | remote << 20;
}
