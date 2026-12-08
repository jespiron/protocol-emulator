"""CPU benchmark access exclusively through Tiny Tapeout pins."""
import hashlib

from cocotb.triggers import FallingEdge, RisingEdge, Timer
from cocotb_tests.benchmark_programs import uart, spi, combined


class Adapter:
    name = "cpu"

    def __init__(self, dut, spec, image=None, tuned=False):
        self.dut, self.spec = dut, spec
        self.host_mode = "nibble commands on 8-bit host input"
        self.inputs = {1: 1, 3: 1}
        self.pins = dict(uart_tx=0, uart_rx=1) if spec.workload == "uart" else dict(cs=0, sck=1, mosi=2, miso=3)

        if spec.workload == "combined":
            self.pins.update(uart_tx=4, uart_rx=5)
            self.inputs[5] = 1

    def drive(self, pin, value):
        self.inputs[pin] = value

    def drive_input(self, pin, value):
        self.drive(pin, value)
        self.dut.uio_in.value = sum(self.level(p) << p for p in range(8))

    def level(self, pin):
        return ((int(self.dut.uio_out.value) >> pin) & 1) if (int(self.dut.uio_oe.value) >> pin) & 1 else self.inputs.get(pin, 1)

    async def bus_run(self):
        while True:
            await FallingEdge(self.dut.clk)
            await Timer(1, unit="ns")
            # The input buffers see the resolved physical pad, including our drive.
            self.dut.uio_in.value = sum(self.level(p) << p for p in range(8))

    async def command(self, op, value=0):
        await FallingEdge(self.dut.clk)
        self.dut.ui_in.value = (op << 4) | (value & 15)
        await FallingEdge(self.dut.clk)
        self.dut.ui_in.value = 0
        await FallingEdge(self.dut.clk)
        return int(self.dut.uo_out.value)

    async def setup(self, tuned=False):
        self.dut.ena.value = 1
        self.dut.ui_in.value = 0
        self.dut.uio_in.value = 0xFF
        self.dut.rst_n.value = 0
        for _ in range(6):
            await FallingEdge(self.dut.clk)
        self.dut.rst_n.value = 1
        await FallingEdge(self.dut.clk)
        program = uart(self.spec.bit_cycles, tuned=tuned) if self.spec.workload == "uart" else spi(self.spec.spi_half_cycles, self.spec.transaction_bytes, tuned=tuned)
        if self.spec.workload == "combined":
            program = combined(self.spec.bit_cycles, self.spec.spi_half_cycles, self.spec.transaction_bytes, tuned=tuned)
        if len(program) > 1024:
            raise NotImplementedError("firmware exceeds physical instruction SRAM")
        self.configuration_metadata = dict(firmware_sha256=hashlib.sha256(bytes(program)).hexdigest(),
                                           firmware_bytes=len(program))
        for op in (1, 2, 3):
            await self.command(op, 0)
        for byte in program:
            await self.command(4, byte)
            await self.command(5, byte >> 4)

    async def start(self):
        await self.command(8, 1)

    async def service(self, context, accounting):
        if self.spec.workload == "combined":
            await self.combined_service(context, accounting)
            return
        tx_stream, rx_stream = ("uart_tx", "uart_rx") if self.spec.workload == "uart" else ("spi_tx", "spi_rx")
        sent = 0
        values = accounting.expected[tx_stream]
        while True:
            level = await self.command(0xC)
            # One serialized host loop supplies and drains the same physical link.
            if not level & 0x40:
                value = await self.command(9)
                accounting.deliver(rx_stream, value, context.cycle)
            if sent < self.spec.released(tx_stream, context.cycle) and not level & 0x80:
                await self.command(6, values[sent])
                await self.command(7, values[sent] >> 4)
                sent += 1

    async def combined_service(self, context, accounting):
        sent = received = 0
        while True:
            level = await self.command(0xC)
            if not level & 0x40:
                value = await self.command(9)
                stream = "uart_rx" if received % 2 == 0 else "spi_rx"
                accounting.deliver(stream, value, context.cycle)
                received += 1
            # Explicit firmware ownership: UART byte followed by SPI byte.
            if sent < self.spec.released("uart_tx", context.cycle) and ((level >> 3) & 7) <= 2:
                for stream in ("uart_tx", "spi_tx"):
                    value = accounting.expected[stream][sent]
                    await self.command(6, value)
                    await self.command(7, value >> 4)
                sent += 1
