# JK08A (`7mfk`) Serial EEPROM (`nonvolatile`) Architecture

This specification documents the on-board SPI Serial EEPROM driver, bus framing,
integrity checks, and persisted state block layout of stock `23710-JK08A`
(`7mfk`, Renesas SH7058).

## Hardware Interface and Bus Framing

- **Controller:** SH7058 `SCI2` (`0xFFFFF010..0xFFFFF016`) operating in clocked
  synchronous SPI mode.
- **Chip Select (CS):** Active-low on SH7058 Port C bit 4 (`PCDR` `0xFFFFF73E`,
  masked with `0xFFEF` to assert and `0x0010` to deassert). Port C is initialized
  at startup by `sh7058_port_c_startup_init` (`0x00028CDC`: `PCIOR=0x15`,
  `PCCR=0x55`, `PCDR=0x15`, leaving CS deasserted high).
- **Device protocol:** Standard 16-bit byte-addressed SPI EEPROM (`25C320`/
  `25LC640` class, 32-byte page erase/write granularity) using opcodes:
  - `0x06` (`WREN`): `sci2_eeprom_write_enable_wren` (`0x00068952`)
  - `0x04` (`WRDI`): `sci2_eeprom_write_disable_wrdi` (`0x000688AC`)
  - `0x03` (`READ`): `sci2_eeprom_word_read` (`0x00066BD0`),
    `sci2_eeprom_byte_read` (`0x00066D84`),
    `sci2_eeprom_buffer_read` (`0x00066EFC`),
    `sci2_eeprom_word_read_ext` (`0x0006709A`)
  - `0x02` (`WRITE`): `sci2_eeprom_32byte_page_erase` (`0x00066510`, writes
    32 bytes of `0xFF`), `sci2_eeprom_word_write` (`0x000666B0`),
    `sci2_eeprom_byte_write` (`0x00066868`),
    `sci2_eeprom_buffer_write` (`0x000669FA`),
    `sci2_eeprom_word_write_ext` (`0x00066BA2`)
- **Bus arbitration:** Every transaction acquires `SCI2` via
  `sci2_eeprom_bus_acquire` (`0x000670C2`: saves `PLIR`, `BRR2`, `SDCR2`; sets
  `SMR2=0x80`, `SDCR2=0xFA`, `BRR2=1`, clears `SSR2` error flags, enables
  `SCR2.TE|RE=0x30`) and restores the saved registers via
  `sci2_eeprom_bus_release` (`0x0006714C`).
- **Word indexing:** Narrow word helpers (`0x000666B0`, `0x00066BD0`) take an
  8-bit word index and transmit byte address `index << 1` (covering byte
  addresses `0x0000..0x01FE`, words `0x00..0xFF`). Extended word wrappers
  (`0x00066BA2`, `0x0006709A`) take a 16-bit word index (`index << 1`) and
  delegate to the 16-bit byte-addressed buffer routines (`0x000669FA`,
  `0x00066EFC`) for extended storage above `0x0200`.

## Integrity Verification and Recovery Logic

1. **SPI read retry (`sci2_eeprom_word_read`, `0x00066BD0`):** Retries word
   reads across SCI2 polling loops on transient bus read mismatch.
2. **Double-read stability check (`eeprom_word_read_with_stability_check`,
   `0x0006727C`):** Reads the requested EEPROM word twice through `0x00066BD0`
   and accepts the value only when consecutive reads agree; used for VIN/CalID,
   CVN, NATS, OBD MIL distance, work support trims, MAF trim, and diagnostic
   startup tables.
3. **Bitwise-complement redundancy (`word ^ complement == 0xFFFF`):** All
   learned engine-control calibration words are stored as primary + bitwise
   inverted complement pairs both in Serial EEPROM and in retained KAM RAM:
   - Checked at load time by `idle_air_volume_eeprom_loader` (`0x00043B54`),
     `idle_air_volume_eeprom_init_loader` (`0x00053FC0`), and
     `throttle_bank_balance_eeprom_init_loader` (`0x00054074`).
   - Verified across 11 retained RAM word pairs at startup by
     `startup_complement_word_pairs_verifier` (`0x00026FD0`); on mismatch,
     `startup_eeprom_learned_values_recovery` (`0x00026F5A`) reloads IAVL,
     throttle bank balance, APP closed position, and ETC servo limits from
     EEPROM.
   - Retained KAM RAM also carries an 8-bit additive checksum verified by
     `startup_retained_ram_checksum_compute` (`0x00026DC4`) and dual-bank 64-cell
     LTFT bounds check `startup_ltft_grid_bounds_verifier` (`0x00026EA0`).
4. **EEPROM/KAM fault monitoring:**
   - `eeprom_kam_p0603_integrity_monitor` (`0x0008D644`) validates word `0x0007`
     and EEPROM fault flags `0x79`/`0x7A`, reporting DTC `0x72` (`P0603`).
   - Startup loaders gate EEPROM access on DTC record `0x7A` via
     `eeprom_dtc_record_byte1_bit7_predicate` (`0x00025EC8`).

## Persisted State Block Map (Word Indices)

| Word Index (Hex) | Byte Address (Hex) | Function / Owner | Persisted Data & Redundancy |
|---|---|---|---|
| `0x0000..0x0002` + `0x0078..0x007A` | `0x0000..0x0005`, `0x00F0..0x00F5` | `throttle_servo_eeprom_limits_loader` (`0x000CCB7C`), `eeprom_adaptive_backup_test_restore_fsm` (`0x000AA400`) | Bank 1 ETC closed-stop / servo limits (3 primary + 3 bitwise-complement words) |
| `0x0003..0x0004` + `0x007B..0x007C` | `0x0006..0x0009`, `0x00F6..0x00F9` | `app_closed_position_eeprom_loader` (`0x0006E798`) | Dual-channel APP closed-position learned words + bitwise complements |
| `0x0007` | `0x000E..0x000F` | `eeprom_kam_p0603_integrity_monitor` (`0x0008D644`) | KAM / EEPROM integrity sentinel word (DTC `0x72` `P0603`) |
| `0x0008..0x006E`, `0x00F0` | `0x0010..0x00DD`, `0x01E0..0x01E1` | `edr_eeprom_record_write_and_verify_fsm` (`0x000A8398`), `edr_diag_eeprom_read_erase_executor` (`0x000A8E96`), table `edr_eeprom_record_word_address_table` (`0x00023FA4`) | Event Data Recorder (EDR) event records and write-verify slots |
| `0x0071` + `0x0072` (+ ext pair) | `0x00E2..0x00E5` | `throttle_bank_balance_eeprom_init_loader` (`0x00054074`) | Dual-bank throttle balance learning (`w1 ^ w2 == 0xFFFF`) |
| `0x0074`, `0x007E` | `0x00E8..0x00E9`, `0x00FC..0x00FD` | `work_support_stored_adjustment_import` (`0x000686B8`) | CONSULT Work Support stored idle RPM / ignition timing adjustments |
| `0x0075` + `0x004F`, `0x0076` (+ comp) | `0x00EA..0x00ED`, `0x009E..0x009F` | `idle_air_volume_eeprom_loader` (`0x00043B54`), `idle_air_volume_eeprom_init_loader` (`0x00053FC0`) | Idle Air Volume Learning (IAVL) primary + bitwise complement (`w1 ^ w2 == 0xFFFF`) |
| `0x007F` | `0x00FE..0x00FF` | `maf_calibration_coefficient_import` (`0x00068724`), `maf_calibration_eeprom_import_dispatch` (`0x00068794`) | Factory MAF calibration trim coefficient (with ROM fallback on state 8) |
| `0x00F8..0x00F9` | `0x01F0..0x01F3` | `obd_mil_distance_eeprom_init_loader` (`0x0003A436`) | OBD Mode 01 PID `0x21` 24-bit distance traveled with MIL illuminated |
| `0x00FF` (+ sequence) | `0x01FE..` | `nats_eeprom_words_startup_loader` (`0x000BCC58`) | NATS immobilizer key / security synchronization words |
| `0x0100..0x0102` + `0x0105..0x0107` | `0x0200..0x0205`, `0x020A..0x020F` | `throttle_servo_eeprom_limits_loader` (`0x000CCB7C`), `eeprom_adaptive_backup_test_restore_fsm` (`0x000AA400`) | Bank 2 ETC closed-stop / servo limits (3 primary + 3 bitwise-complement words, extended address space) |
| VIN / CalID / CVN / Diag table | via `0x0006727C` / `0x00067358` | `eeprom_vin_and_calid_startup_loader` (`0x0003527A`), `eeprom_cvn_word_pair_loader` (`0x00034ABE`), `eeprom_diag_table_startup_loader` (`0x000BB728`) | Stored VIN, Calibration ID, CVN word pairs, and persisted diagnostic table entries |
| Runtime write queue | via `0x00068254` -> `0x00067358` | `eeprom_request_service_scheduler_entry` (`0x00068254`), `eeprom_request_dispatch` (`0x00067358`) | Asynchronous periodic EEPROM read/write/verify request dispatcher |
