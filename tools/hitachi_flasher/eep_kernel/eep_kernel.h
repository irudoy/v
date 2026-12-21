#ifndef VQ_EEP_KERNEL_H
#define VQ_EEP_KERNEL_H

#include <stdint.h>

/* Kernel protocol version (v1.1 = SF 0xA0..0xA7 + ISO-TP MF read 0xA8/0xA9) */
#define EEP_KERNEL_VER_MAJOR 1U
#define EEP_KERNEL_VER_MINOR 1U

/* ISO-TP Single Frame and Multi-Frame bounds */
#define EEP_ISOTP_SF_MAX_LEN 7U
#define EEP_READ_CHUNK_MAX   5U
#define EEP_STAGE_CHUNK_MAX  4U
#define EEP_MEM_READ_MAX     496U        /* 2-byte header + 496 B = 498 <= 512 B HW ISO-TP */
#define EEP_MEM_MAX_END      0x00180000UL /* Upper bound of SH7059 1.5 MiB internal ROM */

/* ST M95320 geometry (4 KiB, 32-byte page) */
#define EEP_TOTAL_SIZE 4096U
#define EEP_PAGE_SIZE 32U
#define EEP_PAGE_MASK (EEP_PAGE_SIZE - 1U)

/* CAN command IDs (0x7E0 -> 0x7E8, DLC=8) */
#define EEP_CMD_PING        0xA0U
#define EEP_CMD_READ_SR     0xA1U
#define EEP_CMD_READ_CHUNK  0xA2U
#define EEP_CMD_CRC16_RANGE 0xA3U
#define EEP_CMD_ARM_WRITE   0xA4U
#define EEP_CMD_STAGE_PAGE  0xA5U
#define EEP_CMD_COMMIT_PAGE 0xA6U
#define EEP_CMD_REBOOT      0xA7U
#define EEP_CMD_READ_MEM    0xA8U
#define EEP_CMD_CRC16_MEM   0xA9U

#define EEP_RESP_OFFSET     0x40U
#define EEP_RESP_NRC        0x7FU

/* Error codes returned in [0x7F, cmd, err, ...] */
#define EEP_ERR_OK          0x00U
#define EEP_ERR_UNKNOWN_CMD 0x01U
#define EEP_ERR_RANGE       0x02U
#define EEP_ERR_LOCKED      0x03U
#define EEP_ERR_AUTH        0x04U
#define EEP_ERR_NOT_STAGED  0x05U
#define EEP_ERR_CRC         0x06U
#define EEP_ERR_BUSY        0x07U
#define EEP_ERR_PROTECTED   0x08U
#define EEP_ERR_WEL         0x09U
#define EEP_ERR_WIP_TIMEOUT 0x0AU
#define EEP_ERR_WRDI        0x0BU
#define EEP_ERR_VERIFY      0x0CU
#define EEP_ERR_SPI_TIMEOUT 0x0DU
#define EEP_ERR_SPI_ORER    0x0EU
#define EEP_ERR_SPI_TEND    0x0FU

/* PING flags byte */
#define EEP_FLAG_WRITE_ARMED 0x01U
#define EEP_FLAG_SCI2_READY  0x02U
#define EEP_FLAG_MEM_READ_MF 0x04U

/* Dispatch return actions */
#define EEP_ACTION_REPLY    0
#define EEP_ACTION_REBOOT   1
#define EEP_ACTION_MF_START 2

/* SH7058 / SH7059 identical MMIO addresses */
#define MMIO_SCI2_SMR   (*(volatile uint8_t  *)0xFFFFF010UL)
#define MMIO_SCI2_BRR   (*(volatile uint8_t  *)0xFFFFF011UL)
#define MMIO_SCI2_SCR   (*(volatile uint8_t  *)0xFFFFF012UL)
#define MMIO_SCI2_TDR   (*(volatile uint8_t  *)0xFFFFF013UL)
#define MMIO_SCI2_SSR   (*(volatile uint8_t  *)0xFFFFF014UL)
#define MMIO_SCI2_RDR   (*(volatile uint8_t  *)0xFFFFF015UL)
#define MMIO_SCI2_SDCR  (*(volatile uint8_t  *)0xFFFFF016UL)

#define MMIO_PCIOR      (*(volatile uint16_t *)0xFFFFF73AUL)
#define MMIO_PCCR       (*(volatile uint16_t *)0xFFFFF73CUL)
#define MMIO_PCDR       (*(volatile uint16_t *)0xFFFFF73EUL)

#define MMIO_PLIOR      (*(volatile uint16_t *)0xFFFFF756UL)
#define MMIO_PLCRH      (*(volatile uint16_t *)0xFFFFF758UL)
#define MMIO_PLCRL      (*(volatile uint16_t *)0xFFFFF75AUL)
#define MMIO_PLIR       (*(volatile uint16_t *)0xFFFFF75CUL)
#define MMIO_PLDR       (*(volatile uint16_t *)0xFFFFF75EUL)

#define MMIO_ATU_TCNT1B (*(volatile uint16_t *)0xFFFFF442UL)
#define MMIO_ATU_TSR1B  (*(volatile uint16_t *)0xFFFFF460UL)
#define MMIO_ATU_TIER1B (*(volatile uint16_t *)0xFFFFF464UL)

#define MMIO_INTC_IPRD  (*(volatile uint16_t *)0xFFFFED06UL)
#define MMIO_INTC_IPRL  (*(volatile uint16_t *)0xFFFFED16UL)

#define MMIO_HCAN1_IRR    (*(volatile uint16_t *)0xFFFFD808UL)
#define MMIO_HCAN1_IMR    (*(volatile uint16_t *)0xFFFFD80AUL)
#define MMIO_HCAN1_TXPR0  (*(volatile uint16_t *)0xFFFFD820UL)
#define MMIO_HCAN1_TXACK0 (*(volatile uint16_t *)0xFFFFD830UL)
#define MMIO_HCAN1_RXPR0  (*(volatile uint16_t *)0xFFFFD840UL)
#define MMIO_HCAN1_MBIMR0 (*(volatile uint16_t *)0xFFFFD850UL)
#define MMIO_HCAN1_MBIMR1 (*(volatile uint16_t *)0xFFFFD852UL)

#define MMIO_HCAN1_MB28_ID   (*(volatile uint16_t *)0xFFFFDC80UL)
#define MMIO_HCAN1_MB28_CTRL (*(volatile uint8_t  *)0xFFFFDC84UL)
#define MMIO_HCAN1_MB28_DLC  (*(volatile uint8_t  *)0xFFFFDC85UL)
#define MMIO_HCAN1_MB28_DATA ((volatile uint8_t   *)0xFFFFDC88UL)

#define MMIO_HCAN1_MB29_ID   (*(volatile uint16_t *)0xFFFFDCA0UL)
#define MMIO_HCAN1_MB29_DATA ((volatile uint8_t   *)0xFFFFDCA8UL)

#define HCAN1_MB28_MASK 0x1000U /* TX 0x7E8 */
#define HCAN1_MB29_MASK 0x2000U /* RX 0x7E0 */

#define PCDR_EEPROM_CS_MASK 0x0010U
#define PLDR_WDT_MASK       0x0020U

/* ST M95320 SPI opcodes */
#define M95320_OP_WRDI 0x04U
#define M95320_OP_RDSR 0x05U
#define M95320_OP_WREN 0x06U
#define M95320_OP_READ 0x03U
#define M95320_OP_WRITE 0x02U

#define M95320_SR_WIP 0x01U
#define M95320_SR_WEL 0x02U

void eep_kernel_init(void);
void eep_kernel_wdt_service(void);
int eep_kernel_dispatch(const uint8_t *rx_pdu, uint8_t rx_len, uint8_t *tx_pdu, uint8_t *tx_len);
int eep_kernel_poll_once(void);
void eep_kernel_main_loop(void);
void eep_kernel_halt_for_wdt(void) __attribute__((noreturn));

#endif /* VQ_EEP_KERNEL_H */
