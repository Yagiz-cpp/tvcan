# Kernel to build for. To use another one: make KVER=<version>
KVER ?= $(shell uname -r)
KDIR ?= /lib/modules/$(KVER)/build

obj-m := tvcan.o

all:
	$(MAKE) -C $(KDIR) M=$(CURDIR) modules

# Load and test the module in a virtual machine, never on this computer.
vmtest: all
	./tests/run_vm.sh $(KVER)

clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR) clean

.PHONY: all vmtest clean
