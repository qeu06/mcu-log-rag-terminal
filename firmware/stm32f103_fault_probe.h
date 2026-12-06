#ifndef STM32F103_FAULT_PROBE_H
#define STM32F103_FAULT_PROBE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/**
 * Enable Cortex-M3 divide-by-zero trap (SCB->CCR.DIV_0_TRP) and report any
 * previous RCC->CSR watchdog reset flags over USART1.
 */
void FaultProbe_Init(void);

/**
 * Poll USART1 for single-character or newline-terminated test commands from
 * the PC terminal (PING, TEST_BUSFAULT, TEST_DIV0, TEST_I2C_HANG).
 * Call periodically in your main loop.
 */
void FaultProbe_PollUartCommand(void);

/** Trigger 3 classic STM32F103 faults for Stage 5 verification. */
void FaultProbe_TriggerBusFault(void);
void FaultProbe_TriggerDivZeroUsageFault(void);
void FaultProbe_TriggerI2cDeadlockAssert(void);

/**
 * C-level HardFault reporter invoked by HardFault_Handler assembly trampoline.
 * Outputs SCB->HFSR, SCB->CFSR, SCB->BFAR, SCB->MMFAR and stacked R0..PSR
 * directly via USART1 polling so no interrupts or SysTick are required.
 */
void FaultProbe_ReportHardFault(const uint32_t *stacked_frame);

#ifdef __cplusplus
}
#endif

#endif /* STM32F103_FAULT_PROBE_H */
