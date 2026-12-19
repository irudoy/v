#include "eep_kernel.h"

void eep_kernel_main_loop(void)
{
    while (eep_kernel_poll_once() == 0) {
    }
    eep_kernel_halt_for_wdt();
}
