#include "eep_kernel.h"

/* Bounded spin counts (keep well below external WDT timeout while polling WDT). */
#define SPI_TIMEOUT_SPINS 4096U
#define WIP_TIMEOUT_POLLS 4096U
#define WIP_POLL_DELAY_SPINS 32U /* ~38 ms total budget at 80 MHz (M95320 t_W max = 5 ms) */
#define CAN_TX_TIMEOUT_SPINS 65536U

/* Kernel runtime state (zeroed in .eep_bss on entry -> read-only by default). */
#define EEP_BSS __attribute__((section(".eep_bss")))
static uint8_t g_write_armed EEP_BSS;
static uint8_t g_sci2_ready EEP_BSS;
static uint8_t g_staged[EEP_PAGE_SIZE] EEP_BSS;
static uint8_t g_page_buf[EEP_PAGE_SIZE] EEP_BSS;

static void clear_staged(void)
{
    uint8_t i;
    for (i = 0U; i < EEP_PAGE_SIZE; ++i) {
        g_staged[i] = 0U;
    }
}

static void short_delay(uint32_t count)
{
    volatile uint32_t i;
    for (i = 0U; i < count; ++i) {
    }
}

void eep_kernel_wdt_service(void)
{
    if ((MMIO_ATU_TSR1B & 0x0001U) != 0U) {
        MMIO_ATU_TSR1B = 0x0000U;
        MMIO_ATU_TCNT1B = 0x0000U;
        MMIO_PLDR = (uint16_t)(MMIO_PLDR ^ PLDR_WDT_MASK);
    }
}

static uint16_t crc16_ccitt_update(uint16_t crc, uint8_t byte)
{
    uint8_t bit;
    crc ^= (uint16_t)byte;
    for (bit = 0U; bit < 8U; ++bit) {
        if ((crc & 1U) != 0U) {
            crc = (uint16_t)((crc >> 1U) ^ 0x8408U);
        } else {
            crc = (uint16_t)(crc >> 1U);
        }
    }
    return crc;
}

static void spi_cs_low(void)
{
    MMIO_PCDR = (uint16_t)(MMIO_PCDR & (uint16_t)~PCDR_EEPROM_CS_MASK);
}

static void spi_cs_high(void)
{
    MMIO_PCDR = (uint16_t)(MMIO_PCDR | PCDR_EEPROM_CS_MASK);
    short_delay(8U);
}

static void sci2_configure(void)
{
    uint8_t ssr;

    /*
     * Low-ROM boot_sh7058_pfc_and_gpio_init (0x0000258C) leaves Port C at
     * PCIOR=0x0001/PCCR=0x0005/PCDR=0x0001 and Port L at PLCRL=0x0000.
     * Assert CS high first, then enable PC4 (CS, PCCR[9:8]=00), PC2/PC3
     * (TXD2/RXD2), and PL7 (SCK2) using read-modify-write so PL5 (WDT) and
     * PLCRH (HCAN1) stay untouched. Matches 7mfk:00028cdc/00028cea and
     * 1me3b:0002f534/0002f546.
     */
    MMIO_PCDR = (uint16_t)(MMIO_PCDR | 0x0015U);
    MMIO_PCIOR = (uint16_t)(MMIO_PCIOR | 0x0015U);
    MMIO_PCCR = (uint16_t)((MMIO_PCCR & 0xFC00U) | 0x0055U);

    MMIO_PLIOR = (uint16_t)(MMIO_PLIOR | 0x0080U);
    MMIO_PLCRL = (uint16_t)((MMIO_PLCRL & 0x3FFFU) | 0x4000U);
    MMIO_PLIR = (uint16_t)(MMIO_PLIR & 0xFF7FU);

    /* Configure SCI2 in clocked synchronous MSB-first SPI mode (stock parity). */
    MMIO_SCI2_SCR = 0x00U;
    MMIO_SCI2_SMR = 0x80U;
    MMIO_SCI2_SDCR = 0xFAU;
    MMIO_SCI2_BRR = 0x01U;
    short_delay(16U);

    /* Drain stale RDR/RDRF and clear ORER/FER/PER without clearing TDRE. */
    (void)MMIO_SCI2_RDR;
    ssr = MMIO_SCI2_SSR;
    MMIO_SCI2_SSR = (uint8_t)(ssr & 0x87U);
    MMIO_SCI2_SCR = 0x30U;

    g_sci2_ready = 1U;
}

static uint8_t spi_xfer_byte(uint8_t tx, uint8_t *rx_out)
{
    uint32_t spins;
    uint8_t ssr = 0U;
    uint8_t rx;

    for (spins = SPI_TIMEOUT_SPINS; spins > 0U; --spins) {
        ssr = MMIO_SCI2_SSR;
        if ((ssr & 0x80U) != 0U) {
            break;
        }
        eep_kernel_wdt_service();
    }
    if (spins == 0U) {
        return EEP_ERR_SPI_TIMEOUT;
    }

    /* Clear any stale RDRF/ORER left by a prior fault before starting a new byte. */
    if ((ssr & 0x60U) != 0U) {
        (void)MMIO_SCI2_RDR;
        MMIO_SCI2_SSR = (uint8_t)(ssr & 0x87U);
        ssr = MMIO_SCI2_SSR;
    }

    MMIO_SCI2_TDR = tx;
    MMIO_SCI2_SSR = (uint8_t)(ssr & 0x7FU);

    for (spins = SPI_TIMEOUT_SPINS; spins > 0U; --spins) {
        ssr = MMIO_SCI2_SSR;
        if ((ssr & 0x20U) != 0U) {
            (void)MMIO_SCI2_RDR;
            MMIO_SCI2_SSR = (uint8_t)(ssr & 0x87U);
            return EEP_ERR_SPI_ORER;
        }
        if ((ssr & 0x40U) != 0U) {
            break;
        }
        eep_kernel_wdt_service();
    }
    if (spins == 0U) {
        return EEP_ERR_SPI_TIMEOUT;
    }

    rx = MMIO_SCI2_RDR;
    ssr = MMIO_SCI2_SSR;
    MMIO_SCI2_SSR = (uint8_t)(ssr & 0xBFU);
    if (rx_out != (uint8_t *)0) {
        *rx_out = rx;
    }
    return EEP_ERR_OK;
}

static uint8_t spi_wait_tend(void)
{
    uint32_t spins;
    for (spins = SPI_TIMEOUT_SPINS; spins > 0U; --spins) {
        if ((MMIO_SCI2_SSR & 0x04U) != 0U) {
            return EEP_ERR_OK;
        }
        eep_kernel_wdt_service();
    }
    return EEP_ERR_SPI_TEND;
}

static uint8_t m95320_simple_cmd(uint8_t opcode)
{
    uint8_t err;
    spi_cs_low();
    err = spi_xfer_byte(opcode, (uint8_t *)0);
    if (err == EEP_ERR_OK) {
        err = spi_wait_tend();
    }
    spi_cs_high();
    return err;
}

static uint8_t m95320_rdsr(uint8_t *sr_out)
{
    uint8_t err;
    uint8_t sr = 0xFFU;
    spi_cs_low();
    err = spi_xfer_byte(M95320_OP_RDSR, (uint8_t *)0);
    if (err == EEP_ERR_OK) {
        err = spi_xfer_byte(0xFFU, &sr);
    }
    if (err == EEP_ERR_OK) {
        err = spi_wait_tend();
    }
    spi_cs_high();
    if (err == EEP_ERR_OK) {
        *sr_out = sr;
    }
    return err;
}

static uint8_t m95320_read(uint16_t addr, uint8_t *dst, uint16_t len)
{
    uint8_t err;
    uint16_t i;

    spi_cs_low();
    err = spi_xfer_byte(M95320_OP_READ, (uint8_t *)0);
    if (err == EEP_ERR_OK) {
        err = spi_xfer_byte((uint8_t)(addr >> 8U), (uint8_t *)0);
    }
    if (err == EEP_ERR_OK) {
        err = spi_xfer_byte((uint8_t)(addr & 0xFFU), (uint8_t *)0);
    }
    for (i = 0U; err == EEP_ERR_OK && i < len; ++i) {
        err = spi_xfer_byte(0xFFU, &dst[i]);
        if ((i & 0x1FU) == 0x1FU) {
            eep_kernel_wdt_service();
        }
    }
    if (err == EEP_ERR_OK) {
        err = spi_wait_tend();
    }
    spi_cs_high();
    return err;
}

static uint8_t m95320_crc16_range(uint16_t addr, uint16_t len, uint16_t *crc_out)
{
    uint8_t err;
    uint16_t i;
    uint16_t crc = 0xFFFFU;
    uint8_t byte = 0U;

    spi_cs_low();
    err = spi_xfer_byte(M95320_OP_READ, (uint8_t *)0);
    if (err == EEP_ERR_OK) {
        err = spi_xfer_byte((uint8_t)(addr >> 8U), (uint8_t *)0);
    }
    if (err == EEP_ERR_OK) {
        err = spi_xfer_byte((uint8_t)(addr & 0xFFU), (uint8_t *)0);
    }
    for (i = 0U; err == EEP_ERR_OK && i < len; ++i) {
        err = spi_xfer_byte(0xFFU, &byte);
        if (err == EEP_ERR_OK) {
            crc = crc16_ccitt_update(crc, byte);
        }
        if ((i & 0x1FU) == 0x1FU) {
            eep_kernel_wdt_service();
        }
    }
    if (err == EEP_ERR_OK) {
        err = spi_wait_tend();
    }
    spi_cs_high();
    if (err == EEP_ERR_OK) {
        *crc_out = crc;
    }
    return err;
}

static uint8_t m95320_is_bp_protected(uint8_t sr, uint16_t addr, uint8_t len)
{
    uint8_t bp = (uint8_t)((sr >> 2U) & 0x03U);
    uint16_t last = (uint16_t)(addr + (uint16_t)len - 1U);
    if (bp == 3U) {
        return 1U;
    }
    if (bp == 2U && last >= 0x0800U) {
        return 1U;
    }
    if (bp == 1U && last >= 0x0C00U) {
        return 1U;
    }
    return 0U;
}

static uint8_t m95320_write_page_and_verify(
    uint16_t addr,
    const uint8_t *src,
    uint8_t len,
    uint8_t *sr_after_out,
    uint8_t *mismatch_off,
    uint8_t *mismatch_actual,
    uint8_t *mismatch_expected)
{
    uint8_t err;
    uint8_t sr = 0U;
    uint8_t verify_buf[EEP_PAGE_SIZE];
    uint16_t polls;
    uint8_t i;

    err = m95320_rdsr(&sr);
    if (err != EEP_ERR_OK) {
        return err;
    }
    if ((sr & M95320_SR_WIP) != 0U) {
        return EEP_ERR_BUSY;
    }
    if (m95320_is_bp_protected(sr, addr, len) != 0U) {
        return EEP_ERR_PROTECTED;
    }

    /* WREN + verify WEL latch */
    err = m95320_simple_cmd(M95320_OP_WREN);
    if (err != EEP_ERR_OK) {
        return err;
    }
    err = m95320_rdsr(&sr);
    if (err != EEP_ERR_OK) {
        return err;
    }
    if ((sr & M95320_SR_WEL) == 0U) {
        return EEP_ERR_WEL;
    }

    /* Program single page within 32-byte boundary */
    spi_cs_low();
    err = spi_xfer_byte(M95320_OP_WRITE, (uint8_t *)0);
    if (err == EEP_ERR_OK) {
        err = spi_xfer_byte((uint8_t)(addr >> 8U), (uint8_t *)0);
    }
    if (err == EEP_ERR_OK) {
        err = spi_xfer_byte((uint8_t)(addr & 0xFFU), (uint8_t *)0);
    }
    for (i = 0U; err == EEP_ERR_OK && i < len; ++i) {
        err = spi_xfer_byte(src[i], (uint8_t *)0);
    }
    if (err == EEP_ERR_OK) {
        err = spi_wait_tend();
    }
    spi_cs_high();
    if (err != EEP_ERR_OK) {
        (void)m95320_simple_cmd(M95320_OP_WRDI);
        return err;
    }

    /* Poll RDSR.WIP until internal write cycle completes */
    for (polls = WIP_TIMEOUT_POLLS; polls > 0U; --polls) {
        eep_kernel_wdt_service();
        err = m95320_rdsr(&sr);
        if (err != EEP_ERR_OK) {
            return err;
        }
        if ((sr & M95320_SR_WIP) == 0U) {
            break;
        }
        short_delay(WIP_POLL_DELAY_SPINS);
    }
    if (polls == 0U) {
        return EEP_ERR_WIP_TIMEOUT;
    }

    /* Enforce WRDI and verify WEL is clear */
    err = m95320_simple_cmd(M95320_OP_WRDI);
    if (err != EEP_ERR_OK) {
        return err;
    }
    err = m95320_rdsr(&sr);
    if (err != EEP_ERR_OK) {
        return err;
    }
    if ((sr & M95320_SR_WEL) != 0U) {
        return EEP_ERR_WRDI;
    }

    /* Immediate byte-for-byte read-back verification */
    err = m95320_read(addr, verify_buf, (uint16_t)len);
    if (err != EEP_ERR_OK) {
        return err;
    }
    for (i = 0U; i < len; ++i) {
        if (verify_buf[i] != src[i]) {
            *mismatch_off = i;
            *mismatch_actual = verify_buf[i];
            *mismatch_expected = src[i];
            return EEP_ERR_VERIFY;
        }
    }

    *sr_after_out = sr;
    return EEP_ERR_OK;
}

static void hcan1_init_polling(void)
{
    /* Disable ATU-II ch1B and HCAN1 INTC priorities; keep timer ticking for TSR1B polling. */
    MMIO_INTC_IPRD = (uint16_t)(MMIO_INTC_IPRD & (uint16_t)~0x00F0U);
    MMIO_INTC_IPRL = (uint16_t)(MMIO_INTC_IPRL & (uint16_t)~0x000FU);

    /* Mask all HCAN1 interrupts and clear pending mailbox flags. */
    MMIO_HCAN1_IMR = 0xFFFFU;
    MMIO_HCAN1_MBIMR0 = 0xFFFFU;
    MMIO_HCAN1_MBIMR1 = 0xFFFFU;
    MMIO_HCAN1_TXACK0 = HCAN1_MB28_MASK;
    MMIO_HCAN1_RXPR0 = 0xFFFFU;
    MMIO_HCAN1_IRR = 0x0102U;

    /* Reinforce MB28 TX (0x7E8, DLC=8) and MB29 RX (0x7E0) headers. */
    MMIO_HCAN1_MB28_ID = 0x7E80U;
    MMIO_HCAN1_MB28_CTRL = 0x00U;
    MMIO_HCAN1_MB28_DLC = 0x08U;
    MMIO_HCAN1_MB29_ID = 0x7E00U;
}

static void hcan1_tx_frame(const uint8_t frame[8])
{
    uint32_t spins;
    uint8_t i;

    for (spins = CAN_TX_TIMEOUT_SPINS; spins > 0U; --spins) {
        if ((MMIO_HCAN1_TXPR0 & HCAN1_MB28_MASK) == 0U) {
            break;
        }
        eep_kernel_wdt_service();
    }

    MMIO_HCAN1_TXACK0 = HCAN1_MB28_MASK;
    MMIO_HCAN1_MB28_ID = 0x7E80U;
    MMIO_HCAN1_MB28_CTRL = 0x00U;
    MMIO_HCAN1_MB28_DLC = 0x08U;
    for (i = 0U; i < 8U; ++i) {
        MMIO_HCAN1_MB28_DATA[i] = frame[i];
    }
    MMIO_HCAN1_TXPR0 = (uint16_t)(MMIO_HCAN1_TXPR0 | HCAN1_MB28_MASK);

    for (spins = CAN_TX_TIMEOUT_SPINS; spins > 0U; --spins) {
        if ((MMIO_HCAN1_TXACK0 & HCAN1_MB28_MASK) != 0U) {
            MMIO_HCAN1_TXACK0 = HCAN1_MB28_MASK;
            MMIO_HCAN1_IRR = 0x0100U;
            return;
        }
        eep_kernel_wdt_service();
    }
}

void eep_kernel_init(void)
{
    g_write_armed = 0U;
    clear_staged();
    hcan1_init_polling();
    sci2_configure();
}

static void zero_buf(uint8_t *buf, uint8_t len)
{
    uint8_t i;
    for (i = 0U; i < len; ++i) {
        buf[i] = 0U;
    }
}

static void set_nrc(uint8_t *tx, uint8_t *tx_len, uint8_t cmd, uint8_t err)
{
    zero_buf(tx, EEP_ISOTP_SF_MAX_LEN);
    tx[0] = EEP_RESP_NRC;
    tx[1] = cmd;
    tx[2] = err;
    *tx_len = 3U;
}

int eep_kernel_dispatch(const uint8_t *rx, uint8_t rx_len, uint8_t *tx, uint8_t *tx_len)
{
    uint8_t cmd;

    zero_buf(tx, EEP_ISOTP_SF_MAX_LEN);
    if (rx_len == 0U || rx_len > EEP_ISOTP_SF_MAX_LEN) {
        set_nrc(tx, tx_len, 0x00U, EEP_ERR_RANGE);
        return EEP_ACTION_REPLY;
    }
    cmd = rx[0];

    if (cmd == EEP_CMD_PING) {
        uint8_t flags = 0U;
        if (g_write_armed != 0U) {
            flags |= EEP_FLAG_WRITE_ARMED;
        }
        if (g_sci2_ready != 0U) {
            flags |= EEP_FLAG_SCI2_READY;
        }
        tx[0] = (uint8_t)(EEP_CMD_PING | EEP_RESP_OFFSET);
        tx[1] = EEP_ERR_OK;
        tx[2] = (uint8_t)'E';
        tx[3] = (uint8_t)'E';
        tx[4] = (uint8_t)'P';
        tx[5] = (uint8_t)((EEP_KERNEL_VER_MAJOR << 4U) | (EEP_KERNEL_VER_MINOR & 0x0FU));
        tx[6] = flags;
        *tx_len = 7U;
        return EEP_ACTION_REPLY;
    }

    if (cmd == EEP_CMD_READ_SR) {
        uint8_t sr = 0U;
        uint8_t err = m95320_rdsr(&sr);
        if (err != EEP_ERR_OK) {
            set_nrc(tx, tx_len, cmd, err);
            return EEP_ACTION_REPLY;
        }
        uint16_t pcdr = MMIO_PCDR;
        tx[0] = (uint8_t)(EEP_CMD_READ_SR | EEP_RESP_OFFSET);
        tx[1] = EEP_ERR_OK;
        tx[2] = sr;
        tx[3] = (uint8_t)(pcdr >> 8U);
        tx[4] = (uint8_t)(pcdr & 0xFFU);
        tx[5] = MMIO_SCI2_SSR;
        *tx_len = 6U;
        return EEP_ACTION_REPLY;
    }

    if (cmd == EEP_CMD_READ_CHUNK) {
        uint8_t len;
        uint16_t addr;
        uint8_t err;
        if (rx_len < 4U) {
            set_nrc(tx, tx_len, cmd, EEP_ERR_RANGE);
            return EEP_ACTION_REPLY;
        }
        len = rx[1];
        addr = (uint16_t)(((uint16_t)rx[2] << 8U) | (uint16_t)rx[3]);
        if (len == 0U || len > EEP_READ_CHUNK_MAX
            || (uint32_t)addr + (uint32_t)len > EEP_TOTAL_SIZE) {
            set_nrc(tx, tx_len, cmd, EEP_ERR_RANGE);
            return EEP_ACTION_REPLY;
        }
        err = m95320_read(addr, &tx[2], (uint16_t)len);
        if (err != EEP_ERR_OK) {
            set_nrc(tx, tx_len, cmd, err);
            return EEP_ACTION_REPLY;
        }
        tx[0] = (uint8_t)(EEP_CMD_READ_CHUNK | EEP_RESP_OFFSET);
        tx[1] = len;
        *tx_len = (uint8_t)(2U + len);
        return EEP_ACTION_REPLY;
    }

    if (cmd == EEP_CMD_CRC16_RANGE) {
        uint16_t addr;
        uint16_t len;
        uint16_t crc = 0U;
        uint8_t err;
        if (rx_len < 5U) {
            set_nrc(tx, tx_len, cmd, EEP_ERR_RANGE);
            return EEP_ACTION_REPLY;
        }
        addr = (uint16_t)(((uint16_t)rx[1] << 8U) | (uint16_t)rx[2]);
        len = (uint16_t)(((uint16_t)rx[3] << 8U) | (uint16_t)rx[4]);
        if (len == 0U || (uint32_t)addr + (uint32_t)len > EEP_TOTAL_SIZE) {
            set_nrc(tx, tx_len, cmd, EEP_ERR_RANGE);
            return EEP_ACTION_REPLY;
        }
        err = m95320_crc16_range(addr, len, &crc);
        if (err != EEP_ERR_OK) {
            set_nrc(tx, tx_len, cmd, err);
            return EEP_ACTION_REPLY;
        }
        tx[0] = (uint8_t)(EEP_CMD_CRC16_RANGE | EEP_RESP_OFFSET);
        tx[1] = EEP_ERR_OK;
        tx[2] = (uint8_t)(crc >> 8U);
        tx[3] = (uint8_t)(crc & 0xFFU);
        *tx_len = 4U;
        return EEP_ACTION_REPLY;
    }

    if (cmd == EEP_CMD_ARM_WRITE) {
        uint8_t mode;
        if (rx_len < 2U) {
            g_write_armed = 0U;
            clear_staged();
            set_nrc(tx, tx_len, cmd, EEP_ERR_AUTH);
            return EEP_ACTION_REPLY;
        }
        mode = rx[1];
        if (mode == 0U) {
            g_write_armed = 0U;
            clear_staged();
            (void)m95320_simple_cmd(M95320_OP_WRDI);
            tx[0] = (uint8_t)(EEP_CMD_ARM_WRITE | EEP_RESP_OFFSET);
            tx[1] = EEP_ERR_OK;
            tx[2] = 0U;
            *tx_len = 3U;
            return EEP_ACTION_REPLY;
        }
        if (mode == 1U && rx_len == 7U
            && rx[2] == (uint8_t)'W' && rx[3] == (uint8_t)'R'
            && rx[4] == (uint8_t)'E' && rx[5] == (uint8_t)'N'
            && rx[6] == 0x5AU) {
            g_write_armed = 1U;
            clear_staged();
            tx[0] = (uint8_t)(EEP_CMD_ARM_WRITE | EEP_RESP_OFFSET);
            tx[1] = EEP_ERR_OK;
            tx[2] = 1U;
            *tx_len = 3U;
            return EEP_ACTION_REPLY;
        }
        g_write_armed = 0U;
        clear_staged();
        set_nrc(tx, tx_len, cmd, EEP_ERR_AUTH);
        return EEP_ACTION_REPLY;
    }

    if (cmd == EEP_CMD_STAGE_PAGE) {
        uint8_t off;
        uint8_t len;
        uint8_t i;
        if (g_write_armed == 0U) {
            set_nrc(tx, tx_len, cmd, EEP_ERR_LOCKED);
            return EEP_ACTION_REPLY;
        }
        if (rx_len < 4U) {
            set_nrc(tx, tx_len, cmd, EEP_ERR_RANGE);
            return EEP_ACTION_REPLY;
        }
        off = rx[1];
        len = rx[2];
        if (len == 0U || len > EEP_STAGE_CHUNK_MAX
            || (uint32_t)rx_len < (uint32_t)(3U + len)
            || (uint32_t)off + (uint32_t)len > EEP_PAGE_SIZE) {
            set_nrc(tx, tx_len, cmd, EEP_ERR_RANGE);
            return EEP_ACTION_REPLY;
        }
        for (i = 0U; i < len; ++i) {
            g_page_buf[off + i] = rx[3U + i];
            g_staged[off + i] = 1U;
        }
        tx[0] = (uint8_t)(EEP_CMD_STAGE_PAGE | EEP_RESP_OFFSET);
        tx[1] = EEP_ERR_OK;
        tx[2] = off;
        tx[3] = len;
        *tx_len = 4U;
        return EEP_ACTION_REPLY;
    }

    if (cmd == EEP_CMD_COMMIT_PAGE) {
        uint8_t len;
        uint16_t addr;
        uint16_t want_crc;
        uint16_t calc_crc = 0xFFFFU;
        uint8_t sr_after = 0U;
        uint8_t mis_off = 0U;
        uint8_t mis_act = 0U;
        uint8_t mis_exp = 0U;
        uint8_t i;
        uint8_t err;

        if (g_write_armed == 0U) {
            set_nrc(tx, tx_len, cmd, EEP_ERR_LOCKED);
            return EEP_ACTION_REPLY;
        }
        if (rx_len < 6U) {
            set_nrc(tx, tx_len, cmd, EEP_ERR_RANGE);
            return EEP_ACTION_REPLY;
        }
        len = rx[1];
        addr = (uint16_t)(((uint16_t)rx[2] << 8U) | (uint16_t)rx[3]);
        want_crc = (uint16_t)(((uint16_t)rx[4] << 8U) | (uint16_t)rx[5]);
        if (len == 0U || len > EEP_PAGE_SIZE
            || (uint32_t)addr + (uint32_t)len > EEP_TOTAL_SIZE
            || (uint32_t)(addr & EEP_PAGE_MASK) + (uint32_t)len > EEP_PAGE_SIZE) {
            set_nrc(tx, tx_len, cmd, EEP_ERR_RANGE);
            return EEP_ACTION_REPLY;
        }
        for (i = 0U; i < len; ++i) {
            if (g_staged[i] == 0U) {
                set_nrc(tx, tx_len, cmd, EEP_ERR_NOT_STAGED);
                return EEP_ACTION_REPLY;
            }
        }

        calc_crc = crc16_ccitt_update(calc_crc, rx[2]);
        calc_crc = crc16_ccitt_update(calc_crc, rx[3]);
        calc_crc = crc16_ccitt_update(calc_crc, len);
        for (i = 0U; i < len; ++i) {
            calc_crc = crc16_ccitt_update(calc_crc, g_page_buf[i]);
        }
        if (calc_crc != want_crc) {
            set_nrc(tx, tx_len, cmd, EEP_ERR_CRC);
            tx[3] = (uint8_t)(calc_crc >> 8U);
            tx[4] = (uint8_t)(calc_crc & 0xFFU);
            *tx_len = 5U;
            return EEP_ACTION_REPLY;
        }

        err = m95320_write_page_and_verify(
            addr, g_page_buf, len, &sr_after, &mis_off, &mis_act, &mis_exp);
        if (err != EEP_ERR_OK) {
            set_nrc(tx, tx_len, cmd, err);
            if (err == EEP_ERR_VERIFY) {
                tx[3] = mis_off;
                tx[4] = mis_act;
                tx[5] = mis_exp;
                *tx_len = 6U;
            }
            return EEP_ACTION_REPLY;
        }

        clear_staged();
        tx[0] = (uint8_t)(EEP_CMD_COMMIT_PAGE | EEP_RESP_OFFSET);
        tx[1] = EEP_ERR_OK;
        tx[2] = rx[2];
        tx[3] = rx[3];
        tx[4] = len;
        tx[5] = sr_after;
        *tx_len = 6U;
        return EEP_ACTION_REPLY;
    }

    if (cmd == EEP_CMD_REBOOT) {
        if (rx_len < 3U || rx[1] != 0x5AU || rx[2] != 0xA5U) {
            set_nrc(tx, tx_len, cmd, EEP_ERR_AUTH);
            return EEP_ACTION_REPLY;
        }
        g_write_armed = 0U;
        clear_staged();
        (void)m95320_simple_cmd(M95320_OP_WRDI);
        tx[0] = (uint8_t)(EEP_CMD_REBOOT | EEP_RESP_OFFSET);
        tx[1] = EEP_ERR_OK;
        *tx_len = 2U;
        return EEP_ACTION_REBOOT;
    }

    set_nrc(tx, tx_len, cmd, EEP_ERR_UNKNOWN_CMD);
    return EEP_ACTION_REPLY;
}

int eep_kernel_poll_once(void)
{
    uint8_t rx_frame[8];
    uint8_t tx_frame[8];
    uint8_t tx_pdu[EEP_ISOTP_SF_MAX_LEN];
    uint8_t tx_len = 0U;
    uint8_t pci;
    uint8_t i;
    int action = EEP_ACTION_REPLY;

    eep_kernel_wdt_service();

    if ((MMIO_HCAN1_RXPR0 & HCAN1_MB29_MASK) == 0U) {
        return 0;
    }
    for (i = 0U; i < 8U; ++i) {
        rx_frame[i] = MMIO_HCAN1_MB29_DATA[i];
    }
    MMIO_HCAN1_RXPR0 = HCAN1_MB29_MASK;
    MMIO_HCAN1_IRR = 0x0002U;

    /* Unwrap ISO 15765-2 Single Frame (PCI high nibble == 0, len in 1..7). */
    pci = rx_frame[0];
    if ((pci & 0xF0U) != 0U || pci == 0U || pci > EEP_ISOTP_SF_MAX_LEN) {
        set_nrc(tx_pdu, &tx_len, 0x00U, EEP_ERR_RANGE);
    } else {
        action = eep_kernel_dispatch(&rx_frame[1], pci, tx_pdu, &tx_len);
    }

    /* Wrap response PDU as ISO 15765-2 Single Frame padded with 0x00 to DLC=8. */
    zero_buf(tx_frame, 8U);
    tx_frame[0] = tx_len;
    for (i = 0U; i < tx_len && i < EEP_ISOTP_SF_MAX_LEN; ++i) {
        tx_frame[1U + i] = tx_pdu[i];
    }

    hcan1_tx_frame(tx_frame);
    return (action == EEP_ACTION_REBOOT) ? 1 : 0;
}
