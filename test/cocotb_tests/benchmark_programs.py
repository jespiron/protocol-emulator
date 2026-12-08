"""Benchmark firmware only: the CPU/action RTL stays unchanged."""
from cocotb_tests.reference.programs import (
    prog_action, action_gpio, action_delay, action_word, action_count_load,
    action_shift, action_count_djnz, action_repeat_n_program,
    action_parallel_gpio, action_push_rx, action_done, run_region, run_region_n,
    wait_region, gpio_write, gpio_oe, jump, wait,
)


def install(words, lane):
    return [byte for slot, word in enumerate(words) for byte in prog_action(slot, word, lane)]


def uart(bit_cycles, *, tuned=False):
    """Two autonomous lanes: continuous TX, start-detecting RX."""
    if not 8 <= bit_cycles <= 256:
        raise NotImplementedError("UART firmware supports 8..256 clocks per bit")
    tx = [
        action_word(0xB, 8),  # pull a payload byte, stall only while idle
        action_gpio(pin=0, out=0, oe=1),
        action_delay(bit_cycles - 3),
        action_count_load(8),
        action_shift(pin=0),
        action_delay(bit_cycles - 3),
        action_count_djnz(4),
        action_gpio(pin=0, out=1),
        action_delay(bit_cycles - (4 if tuned else 2)),
        action_word(8, 0),
    ]
    # SAMPLE/NEXT polls for a low start. Reception is independent of TX.
    rx = [
        action_word(2, 1),
        action_word(6, (3 << 8) | 0),  # sampled high -> poll again
        action_delay(3 * bit_cycles // 2 - 6),
        action_count_load(8),
        action_shift(pin=1, shift_in=True, stream=True),
        action_delay(bit_cycles - 3),
        action_count_djnz(4),
        action_delay(max(0, bit_cycles // 2 - 4) if tuned else bit_cycles - 2),
        action_word(8, 0),
    ]
    program = [gpio_write(0, 1), gpio_oe(0, 1), gpio_oe(1, 0)]
    program += install(tx, 0) + install(rx, 1)
    program += run_region(0, 0) + run_region(0, 1)
    idle = len(program)
    program += jump(idle)
    return program


def spi(half_cycles, transaction_bytes=256, *, tuned=False):
    """Stream one payload in/out per byte; CPU owns transaction boundaries."""
    if not 1 <= half_cycles <= 255 or not 1 <= transaction_bytes <= 256:
        raise NotImplementedError("SPI firmware supports half=1..255 and transactions of 1..256 bytes")
    words = [
        action_count_load(8),
        action_shift(pin=2, msb_first=True, stream=True) |
            action_parallel_gpio(1, out=0, oe=1),
        action_delay(max(0, half_cycles - 4) if tuned else half_cycles),
        action_shift(pin=3, shift_in=True, msb_first=True) |
            action_parallel_gpio(1, out=1, oe=1),
        action_delay(max(0, half_cycles - 2) if tuned else half_cycles),
        action_parallel_gpio(1, out=0, oe=1),
        action_count_djnz(1),
        action_push_rx(),
        action_done(),
    ]
    program = [gpio_write(0, 1), gpio_oe(0, 1), gpio_oe(2, 1),
               gpio_write(1, 0), gpio_oe(1, 1), gpio_oe(3, 0)]
    program += install(words, 0)
    loop = len(program)
    program += [gpio_write(0, 0)] + run_region_n(0, transaction_bytes - 1)
    program += [wait_region(), gpio_write(0, 1)]
    program += wait(4 * (half_cycles + 4)) + jump(loop)
    return program


def combined(bit_cycles, half_cycles, transaction_bytes=256, *, tuned=False):
    """One SPI byte per UART frame; publish RX in UART/SPI order.

    The scalar CPU transmits UART while action lanes receive UART and run
    SPI. Both lanes terminate before the next scalar TX_LOAD. The CPU
    publishes each lane result explicitly, so the shared RX FIFO needs no tags.
    """
    from cocotb_tests.reference.programs import (
        TX_LOAD, shift_out, action_push_result, reg_set, reg_alu, ALU_ADD, djnz,
    )
    if bit_cycles < 32 or half_cycles * 16 + 100 > bit_cycles * 10:
        raise NotImplementedError("combined reference firmware needs UART bits >=32 cycles and SPI to finish within a UART frame")
    rx = [action_word(2, 5), action_word(6, (3 << 8) | 0),
          action_delay(3 * bit_cycles // 2 - 6), action_count_load(8),
          action_shift(pin=5, shift_in=True), action_delay(bit_cycles - 3),
          action_count_djnz(4), action_done()]
    spi_words = [action_count_load(8),
        action_shift(pin=2, msb_first=True, stream=True) | action_parallel_gpio(1, out=0, oe=1),
        action_delay(half_cycles),
        action_shift(pin=3, shift_in=True, msb_first=True) | action_parallel_gpio(1, out=1, oe=1),
        action_delay(half_cycles), action_parallel_gpio(1, out=0, oe=1),
        action_count_djnz(1), action_done()]
    program = [gpio_write(0, 1), gpio_oe(0, 1), gpio_write(1, 0),
               gpio_oe(1, 1), gpio_oe(2, 1), gpio_oe(3, 0),
               gpio_write(4, 1), gpio_oe(4, 1), gpio_oe(5, 0)]
    program += install(spi_words, 0) + install(rx, 1)
    transaction = len(program)
    # SET has an 8-bit immediate, while the register and counter are 16-bit.
    program += reg_set(0, transaction_bytes // 2) + reg_set(1, transaction_bytes - transaction_bytes // 2)
    program += reg_alu(ALU_ADD, 0, 1)
    byte_loop = len(program)
    program += [TX_LOAD] + run_region(0, 1)
    program += [gpio_write(0, 0), gpio_write(4, 0)] + run_region(0, 0)
    # RUN_REGION takes six cycles between scalar pin writes.
    program += wait(bit_cycles - 17)
    for _ in range(8):
        program += [shift_out(4)] + wait(bit_cycles - 11)
    program += [gpio_write(4, 1)] + wait(bit_cycles - 11)
    program += [wait_region()]
    program += action_push_result(high=True, lane=1) + action_push_result(lane=0)
    program += djnz(0, byte_loop)
    program += [gpio_write(0, 1)]
    # At H<=8, loop setup alone provides the required 32-clock CS gap.
    # Keep the conservative wait for larger requested half-periods.
    if not tuned or half_cycles > 8:
        program += wait(4 * (half_cycles + 4))
    program += jump(transaction)
    return program
