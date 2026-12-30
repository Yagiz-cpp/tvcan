// SPDX-License-Identifier: GPL-2.0
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "frame_bits.h"

static int failures;

static void check(const char *name, uint64_t got, uint64_t want)
{
	printf("%-4s %-34s got %6llu, want %6llu\n", got == want ? "ok" : "FAIL",
	       name, (unsigned long long)got, (unsigned long long)want);
	if (got != want)
		failures++;
}

static struct can_frame make_frame(uint32_t id, uint8_t len, uint8_t fill)
{
	struct can_frame frame = { .can_id = id, .len = len };

	memset(frame.data, fill, sizeof(frame.data));
	return frame;
}

/* Every random frame must lie between "no stuffing" and the worst case. */
static void check_limits(void)
{
	unsigned int bad = 0;

	srand(1); /* fixed seed: the same frames on every run */
	for (int n = 0; n < 200000; n++) {
		int extended = rand() & 1;
		struct can_frame frame = { .len = rand() % 9 };
		unsigned int raw, got;

		frame.can_id = extended ? (rand() & CAN_EFF_MASK) | CAN_EFF_FLAG
					: rand() & CAN_SFF_MASK;
		for (int i = 0; i < 8; i++)
			frame.data[i] = rand();

		/* part that can be stuffed, then the 13 fixed bits */
		raw = (extended ? 54 : 34) + 8 * frame.len;
		got = frame_bits(&frame);
		if (got < raw + 13 || got > raw + 13 + (raw - 1) / 4)
			bad++;
	}
	check("random frames outside limits", bad, 0);
}

int main(void)
{
	struct can_frame f;

	/* 34 zero bits: one stuff bit per five, so 34 + 6 + 13 */
	f = make_frame(0x000, 0, 0);
	check("id 000, no data (by hand)", frame_bits(&f), 53);

	/* values published in the qvcan README */
	f = make_frame(0x000, 8, 0x00);
	check("id 000, 8 x 00 (qvcan)", frame_bits(&f), 127);
	f = make_frame(0x555, 8, 0x55);
	check("id 555, 8 x 55 (qvcan)", frame_bits(&f), 112);

	f = make_frame(0x123, 9, 0);
	check("invalid length", frame_bits(&f), 0);

	check_limits();

	printf("%s\n", failures ? "FAILED" : "all passed");
	return failures != 0;
}
