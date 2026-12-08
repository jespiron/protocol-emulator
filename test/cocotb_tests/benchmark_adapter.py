"""Spatial benchmark adapter using the existing pin-level host driver."""
import json
from pathlib import Path

from cocotb_tests.test_chip import ChipPort, CTL
from cocotb_tests.test_mesh_compiled import call


class BenchmarkPort(ChipPort):
    rx_callback = None

    async def mem(self, addr, data=None):
        value = await super().mem(addr, data)
        if data is None and 1024 <= addr < 1280 and self.rx_callback is not None:
            self.rx_callback(value)
        return value


class Adapter:
    name = "spatial"

    def __init__(self, dut, spec, image=None, tuned=False):
        if not image:
            raise ValueError("BENCH_IMAGE must name an explicitly compiled revision-D image")
        stem = Path(image)
        self.interface = json.loads(Path(str(stem) + ".mesh.json").read_text())
        self.plan = json.loads(Path(str(stem) + ".plan.json").read_text())
        if self.interface.get("contract") != "mesh_3x5_edgeio_d":
            raise ValueError("benchmark image does not target the current spatial chip")
        vector = int("".join(reversed(Path(str(stem) + ".hex").read_text().split())), 16)
        self.port = BenchmarkPort(dut, vector, self.interface)
        self.bus = self.port.bus([])
        self.spec, self.dut, self.tuned = spec, dut, tuned
        pins = self.plan["pins"]
        self.pins = {}
        if spec.workload != "spi":
            self.pins.update(uart_tx=pins["tx"], uart_rx=pins["rx"])
        if spec.workload != "uart":
            self.pins.update({p: pins[p] for p in ("cs", "sck", "mosi", "miso")})
        self.host_mode = "four-bit" if self.interface.get("narrow") else "eight-bit"

    def drive(self, pin, value):
        self.bus.drive[(pin, "benchmark")] = value

    def drive_input(self, pin, value):
        self.drive(pin, value)
        self.port.link.apply()

    def level(self, pin):
        return self.bus.level(pin)

    async def bus_run(self):
        await self.bus.run()

    async def setup(self, tuned=False):
        await self.port.start()
        await self.port.open_writer(1024, 256)
        if tuned and self.spec.workload == "uart":
            await self.port._pair(0x02, 0)
            await self.port._pair(0x04, 1)

    async def restart_writer(self):
        if self.tuned:
            # Base and capacity retain their values. Only restart is needed.
            await self.port.write(CTL + 0x0C, 0)
        else:
            await self.port.open_writer(1024, 256)

    async def start(self):
        await self.port.run()

    def accounting_bounds(self):
        # Actual disjoint SRAM regions: TX 0..255, RX 1024..1279.
        # Add FIFO/prefetch slots, one host request and one frame per path.
        bounds, allowance = {}, {}
        if self.spec.workload != "spi":
            bounds.update(uart_tx=262 if self.spec.workload == "uart" else 3,
                          uart_rx=260 if self.spec.workload == "uart" else 3)
            allowance.update(uart_tx=1, uart_rx=2)
        if self.spec.workload != "uart":
            bounds.update(spi_tx=2 * self.spec.transaction_bytes + 6,
                          spi_rx=2 * self.spec.transaction_bytes + 6)
            allowance.update(spi_tx=self.spec.transaction_bytes, spi_rx=self.spec.transaction_bytes)
        return bounds, allowance, sum(bounds.values())

    async def service(self, context, accounting):
        if self.spec.workload == "spi":
            await self.spi_service(context, accounting)
            return
        if self.spec.workload == "combined":
            # Separate coroutines share ChipPort's physical-interface lock.
            import cocotb
            from cocotb.triggers import Combine
            await Combine(cocotb.start_soon(self.uart_direct_service(context, accounting)),
                          cocotb.start_soon(self.spi_service(context, accounting)))
            return
        sent = 0
        consumed = 0
        values = accounting.expected["uart_tx"]
        rx_count = 0
        capacity = 256
        while True:
            # RX is read through the physical host interface before delivery
            # is credited, including every writer restart.
            written = await self.port.written()
            if written > rx_count:
                value = await self.port.mem(1024 + rx_count)
                accounting.deliver("uart_rx", value, context.cycle)
                consumed += 1
                rx_count += 1
            if rx_count == capacity:
                await self.restart_writer()
                rx_count = 0
            if sent < self.spec.released("uart_tx", context.cycle) and await self.port.reader_finished():
                # Baseline sends one-byte regions. Batching is a later,
                # separately measured host/configuration optimization.
                await self.port.mem(0, values[sent])
                if self.tuned:
                    await self.port.write(CTL + 0x06, 0)
                else:
                    await self.port.send(0, 1)
                sent += 1

    async def uart_direct_service(self, context, accounting):
        tx = self.interface["streams"]["send"]
        rx = self.interface["streams"]["recv"]
        if tx["port"] != "held" or rx["port"] != "host":
            raise NotImplementedError("Combined UART requires explicit held/host stream mapping")
        sent = received = 0
        last_overflow_check = -1
        while True:
            status = await self.port.read(CTL + 0x22 + rx["cell"] // 8)
            if status >> (rx["cell"] % 8) & 1:
                value = await self.port.read(CTL + 0x30 + rx["cell"])
                accounting.deliver("uart_rx", value, context.cycle)
                received += 1
            # Overflow is sticky. The scoreboard still checks every byte;
            # the tuned host avoids repeatedly reading an unchanged flag.
            if not self.tuned or (received % 256 == 0 and received != last_overflow_check):
                over = await self.port.read(CTL + 0x24 + rx["cell"] // 8)
                last_overflow_check = received
                if over >> (rx["cell"] % 8) & 1:
                    from protocol_bench.model import BenchmarkFailure
                    raise BenchmarkFailure("UART receive holding register overran")
            if sent < self.spec.released("uart_tx", context.cycle):
                held = await self.port.read(CTL + 0x20 + tx["cell"] // 8)
                if not held >> (tx["cell"] % 8) & 1:
                    await self.port.param(tx["cell"], 7, accounting.expected["uart_tx"][sent])
                    sent += 1

    async def spi_service(self, context, accounting):
        self.port.rx_callback = lambda value: accounting.deliver("spi_rx", value, context.cycle)
        offset = 0
        n = self.spec.transaction_bytes
        while True:
            if offset + n <= self.spec.released("spi_tx", context.cycle):
                step = dict(function="transfer", args={"data": accounting.expected["spi_tx"][offset:offset+n]}, line=0)
                replies = await call(self.dut, self.port, self.interface, step, 0,
                                     self.spec.byte_cycles * (n + 1), 20)
                if len(replies) != n:
                    raise ValueError("SPI function returned the wrong payload length")
                offset += n
                await self.restart_writer()
            else:
                # Poll via the existing host interface, not an internal signal.
                await self.port.reader_finished()
