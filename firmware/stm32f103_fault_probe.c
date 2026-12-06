#include "stm32f103_fault_probe.h"

#include <stddef.h>

/* Direct register definitions so this probe works with HAL, SPL, or bare-metal. */
#define REG32(addr)          (*(volatile uint32_t *)(addr))

#define FP_USART1_SR         REG32(0x40013800UL)
#define FP_USART1_DR         REG32(0x40013804UL)
#define FP_USART_SR_RXNE     (1UL << 5)
#define FP_USART_SR_TC       (1UL << 6)
#define FP_USART_SR_TXE      (1UL << 7)

#define FP_RCC_CSR           REG32(0x40021024UL)
#define FP_RCC_CSR_RMVF      (1UL << 24)
#define FP_RCC_CSR_IWDGRSTF  (1UL << 29)
#define FP_RCC_CSR_WWDGRSTF  (1UL << 30)

#define FP_SCB_CCR           REG32(0xE000ED14UL)
#define FP_SCB_CFSR          REG32(0xE000ED28UL)
#define FP_SCB_HFSR          REG32(0xE000ED2CUL)
#define FP_SCB_MMFAR         REG32(0xE000ED34UL)
#define FP_SCB_BFAR          REG32(0xE000ED38UL)

#define FP_SCB_CCR_DIV0_TRP  (1UL << 4)

static void uart1_putc(char c) {
    while ((FP_USART1_SR & FP_USART_SR_TXE) == 0UL) {
        /* Wait until transmit data register is empty */
    }
    FP_USART1_DR = (uint32_t)(uint8_t)c;
}

static void uart1_flush(void) {
    while ((FP_USART1_SR & FP_USART_SR_TC) == 0UL) {
        /* Wait until shift register finishes last byte before triggering fault */
    }
}

static void uart1_puts(const char *s) {
    while (*s != '\0') {
        if (*s == '\n') {
            uart1_putc('\r');
        }
        uart1_putc(*s++);
    }
}

static void uart1_put_hex32(uint32_t val) {
    static const char hex[] = "0123456789ABCDEF";
    uart1_puts("0x");
    for (int shift = 28; shift >= 0; shift -= 4) {
        uart1_putc(hex[(val >> shift) & 0x0FUL]);
    }
}

static int str_eq(const char *a, const char *b) {
    while (*a && *b) {
        if (*a++ != *b++) {
            return 0;
        }
    }
    return (*a == '\0' && *b == '\0');
}

void FaultProbe_Init(void) {
    /* Enable integer divide-by-zero UsageFault trap on Cortex-M3 */
    FP_SCB_CCR |= FP_SCB_CCR_DIV0_TRP;

    uint32_t csr = FP_RCC_CSR;
    if (csr & FP_RCC_CSR_IWDGRSTF) {
        uart1_puts("[WARN][BOOT] Previous reset cause: IWDG Watchdog Reset (IWDGRSTF=1)\n");
    }
    if (csr & FP_RCC_CSR_WWDGRSTF) {
        uart1_puts("[WARN][BOOT] Previous reset cause: WWDG Watchdog Reset (WWDGRSTF=1)\n");
    }
    FP_RCC_CSR |= FP_RCC_CSR_RMVF;
    uart1_puts("[INFO][BOOT] STM32F103 FaultProbe ready. Commands: PING | TEST_BUSFAULT | TEST_DIV0 | TEST_I2C_HANG\n");
}

void FaultProbe_TriggerBusFault(void) {
    uart1_puts("[INFO][TEST] Step 1: Reading ADC1_CH0=2048 PWM_DUTY=50%...\n");
    uart1_puts("[ERR][MEM] Dereferencing out-of-bounds SRAM pointer 0x20020000...\n");
    uart1_flush();

    /*
     * Synchronous LDR from out-of-bounds SRAM (0x20020000 is beyond STM32F103
     * max SRAM 0x2000FFFF) reliably asserts AHB HRESP=ERROR on STM32F103C8T6/RBT6
     * without stalling the bus (unlike unimplemented FSMC 0x60000000), setting
     * CFSR.PRECISERR=1, BFARVALID=1 and BFAR=0x20020000.
     */
    volatile uint32_t val = REG32(0x20020000UL);
    (void)val;
    /* Fallbacks if a clone chip mirrors SRAM at 0x20020000 */
    val = REG32(0x08100000UL);
    (void)val;
    val = REG32(0x50000000UL);
    (void)val;
    uart1_puts("[WARN][TEST] Bus read did not fault on this MCU revision.\n");
}

void FaultProbe_TriggerDivZeroUsageFault(void) {
    uart1_puts("[INFO][PID] Running sensor scaling computation...\n");
    uart1_puts("[ERR][PID] Sensor scaling divisor=0 detected!\n");
    uart1_flush();
    volatile uint32_t numerator = 1000UL;
    volatile uint32_t divisor = 0UL;
    volatile uint32_t result = numerator / divisor;
    (void)result;
}

void FaultProbe_TriggerI2cDeadlockAssert(void) {
    uart1_puts("[INFO][I2C1] Sending START condition to EEPROM slave 0xA0...\n");
    uart1_puts("[ERR][I2C1] Bus busy deadlock: I2C_SR2.BUSY=1 stuck, I2C_SR1.AF=1\n");
    uart1_puts("[ERR][HAL] assert_failed triggered\n");
    uart1_puts("Wrong parameters value: file Core/Src/i2c_driver.c on line 142\n");
}

void FaultProbe_PollUartCommand(void) {
    static char cmd_buf[40];
    static size_t cmd_len = 0;

    while ((FP_USART1_SR & FP_USART_SR_RXNE) != 0UL) {
        char ch = (char)(FP_USART1_DR & 0xFFUL);
        if (ch == '\r' || ch == '\n') {
            if (cmd_len > 0U) {
                cmd_buf[cmd_len] = '\0';
                cmd_len = 0U;
                if (str_eq(cmd_buf, "PING")) {
                    uart1_puts("[MCU:stm32f103] PONG\n");
                } else if (str_eq(cmd_buf, "TEST_BUSFAULT")) {
                    FaultProbe_TriggerBusFault();
                } else if (str_eq(cmd_buf, "TEST_DIV0")) {
                    FaultProbe_TriggerDivZeroUsageFault();
                } else if (str_eq(cmd_buf, "TEST_I2C_HANG")) {
                    FaultProbe_TriggerI2cDeadlockAssert();
                } else {
                    uart1_puts("[MCU:ECHO] ");
                    uart1_puts(cmd_buf);
                    uart1_puts("\n");
                }
            }
        } else if (cmd_len + 1U < sizeof(cmd_buf)) {
            cmd_buf[cmd_len++] = ch;
        }
    }
}

void FaultProbe_ReportHardFault(const uint32_t *stacked_frame) {
    uart1_puts("\n!!! HardFault_Handler triggered !!!\n");
    uart1_puts("SCB->HFSR = ");  uart1_put_hex32(FP_SCB_HFSR);  uart1_puts("\n");
    uart1_puts("SCB->CFSR = ");  uart1_put_hex32(FP_SCB_CFSR);  uart1_puts("\n");
    uart1_puts("SCB->BFAR = ");  uart1_put_hex32(FP_SCB_BFAR);  uart1_puts("\n");
    uart1_puts("SCB->MMFAR = "); uart1_put_hex32(FP_SCB_MMFAR); uart1_puts("\n");

    if (stacked_frame != NULL) {
        uart1_puts("R0=");   uart1_put_hex32(stacked_frame[0]);
        uart1_puts(" R1=");  uart1_put_hex32(stacked_frame[1]);
        uart1_puts(" R2=");  uart1_put_hex32(stacked_frame[2]);
        uart1_puts(" R3=");  uart1_put_hex32(stacked_frame[3]);
        uart1_puts("\n");
        uart1_puts("R12=");  uart1_put_hex32(stacked_frame[4]);
        uart1_puts(" LR=");  uart1_put_hex32(stacked_frame[5]);
        uart1_puts(" PC=");  uart1_put_hex32(stacked_frame[6]);
        uart1_puts(" PSR="); uart1_put_hex32(stacked_frame[7]);
        uart1_puts("\n");
    }

    uart1_flush();
    while (1) {
        /* Halt in HardFault for terminal inspection */
    }
}

#if defined(__GNUC__)
__attribute__((naked)) void HardFault_Handler(void) {
    __asm volatile(
        "tst lr, #4          \n"
        "ite eq              \n"
        "mrseq r0, msp       \n"
        "mrsne r0, psp       \n"
        "b FaultProbe_ReportHardFault \n"
    );
}
#else
void HardFault_Handler(void) {
    FaultProbe_ReportHardFault(NULL);
}
#endif
