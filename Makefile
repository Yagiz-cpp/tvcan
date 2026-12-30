# Kernel to build for. To use another one: make KVER=<version>
KVER ?= $(shell uname -r)
KDIR ?= /lib/modules/$(KVER)/build

obj-m := tvcan.o
tvcan-y := tvcan_main.o frame_bits.o

all:
	$(MAKE) -C $(KDIR) M=$(CURDIR) modules

# Load and test the module in a virtual machine, never on this computer.
# To run only some tests: make vmtest TESTS="echo bus"
vmtest: all
	./tests/run_vm.sh $(KVER) $(TESTS)

# Show what a flooding attacker does to other nodes, in a virtual machine.
flood: all
	./tests/run_vm.sh $(KVER) flood

# Test the frame length calculation as a normal program.
unittest:
	$(CC) -std=gnu11 -Wall -Wextra -Werror -fsanitize=address,undefined \
		-I. -o tests/test_frame_bits tests/test_frame_bits.c frame_bits.c
	./tests/test_frame_bits

clean:
	rm -f tests/test_frame_bits
	$(MAKE) -C $(KDIR) M=$(CURDIR) clean

.PHONY: all vmtest flood unittest clean
