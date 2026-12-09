#!/usr/bin/env bash
# RB5 Gen2 (QCS8550): move the hot interrupts off the three little cores 0-2.
# Stock msm-irqbalance (PRIO=1,1,1,0,0,0,0,0) keeps video-decoder, NPU/DSP IPC and USB-NIC interrupts on cpu0-2, which then sit at
# ~99% while cpu3-7 are 40-100% idle. usage: rb5_irq_pin.sh [pin|unpin]   (runtime only, not persistent across reboot)
set -u
irq_of() { awk -v pat="$1" '$0 ~ pat {sub(":","",$1); print $1}' /proc/interrupts; }
case "${1:-pin}" in
  pin)
    systemctl stop msmirqbalance 2>/dev/null          # otherwise it undoes the affinity within ~1-2 min
    for i in $(irq_of 'msm-vidc');                     do echo 80 > /proc/irq/$i/smp_affinity; done   # video decoder  -> cpu7
    for i in $(irq_of 'xhci_hcd');                     do echo 40 > /proc/irq/$i/smp_affinity; done   # USB NIC        -> cpu6
    for i in $(irq_of 'ipcc_0') $(irq_of ' hfi$');     do echo 20 > /proc/irq/$i/smp_affinity; done   # DSP IPC / hfi  -> cpu5
    for i in $(irq_of 'glink-native-cdsp');            do echo 10 > /proc/irq/$i/smp_affinity 2>/dev/null; done  # may be refused (0-2 only)
    ;;
  unpin) systemctl start msmirqbalance ;;
esac
for i in $(irq_of 'msm-vidc|xhci_hcd|ipcc_0| hfi$|glink-native-cdsp'); do printf "irq %s -> cpu %s\n" "$i" "$(cat /proc/irq/$i/smp_affinity_list)"; done
