"""MSP v2 to INAV: a flight controller on a serial port (HITL) or INAV's SITL over TCP."""
import socket
import struct
import time

MSP_STATUS = 101
MSP_FEATURE = 36
MSP_SERVO = 103
MSP_MOTOR = 104
MSP_EEPROM_WRITE = 250
MSP2_INAV_STATUS = 0x2000
MSP2_INAV_MISC2 = 0x203A
MSP_SIMULATOR = 0x201F
MSP2_INAV_SAFEHOME = 0x2038
MSP2_INAV_SET_SAFEHOME = 0x2039
MSP2_INAV_FW_APPROACH = 0x204A
MSP2_INAV_SET_FW_APPROACH = 0x204B


def crc8_dvb_s2(data):
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0xD5) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def is_tcp(target):
    """host:port is TCP; COM3, /dev/ttyACM0 are serial ports."""
    return ":" in target and not target.startswith("/")


class Link:
    """One MSP connection: write requests, read MSPv2 replies."""

    def __init__(self, target, baud=115200, timeout=5.0):
        self.target = target
        self.buf = bytearray()
        self.ser = self.sock = None
        if is_tcp(target):
            host, port = target.rsplit(":", 1)
            self.sock = socket.create_connection((host, int(port)), timeout=timeout)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sock.setblocking(False)
        else:
            import serial
            self.ser = serial.Serial(target, baud, timeout=0, write_timeout=1)

    def write(self, data):
        if self.ser:
            self.ser.write(data)
        else:
            self.sock.sendall(data)

    def read(self):
        if self.ser:
            return self.ser.read(4096)
        try:
            data = self.sock.recv(4096)
        except (BlockingIOError, InterruptedError):
            return b""
        if not data:
            raise ConnectionError("INAV closed the connection")
        return data

    def send(self, cmd, payload=b""):
        head = struct.pack("<BHH", 0, cmd, len(payload)) + payload
        self.write(b"$X<" + head + bytes([crc8_dvb_s2(head)]))

    def _frames(self):
        """Complete MSPv2 replies in the buffer: (cmd, payload)."""
        while True:
            i = self.buf.find(b"$X>")
            if i < 0:
                # keep a possible partial header
                del self.buf[:max(0, len(self.buf) - 2)]
                return
            if len(self.buf) < i + 8:
                del self.buf[:i]
                return
            _, code, size = struct.unpack_from("<BHH", self.buf, i + 3)
            if len(self.buf) < i + 9 + size:
                del self.buf[:i]
                return
            frame = bytes(self.buf[i + 3:i + 8 + size])
            ok = crc8_dvb_s2(frame) == self.buf[i + 8 + size]
            del self.buf[:i + 9 + size]
            if ok:
                yield code, frame[5:]

    def receive_many(self, cmds, wait_s):
        """The replies to cmds (a set of command ids) that arrive within wait_s: {cmd: payload}."""
        got = {}
        end = time.monotonic() + wait_s
        while True:
            self.buf += self.read()
            for code, payload in self._frames():
                if code in cmds:
                    got[code] = payload
            if len(got) == len(cmds) or time.monotonic() > end:
                return got
            time.sleep(0.0002)

    def receive(self, cmd, wait_s):
        """The payload of the next reply to cmd, or None after wait_s."""
        return self.receive_many({cmd}, wait_s).get(cmd)

    def request(self, cmd, payload=b"", wait_s=0.5):
        self.send(cmd, payload)
        return self.receive(cmd, wait_s)

    def close(self):
        try:
            if self.ser:
                self.ser.close()
            elif self.sock:
                self.sock.close()
        except OSError:
            pass


def frame_v2(direction, cmd, payload):
    """A raw MSPv2 frame; direction b"<" to the board, b">" from it."""
    head = struct.pack("<BHH", 0, cmd, len(payload)) + payload
    return b"$X" + direction + head + bytes([crc8_dvb_s2(head)])


class Splitter:
    """MSP v1 and v2 frames out of a byte stream, kept raw so they can be passed on unchanged:
    (version, direction, cmd, payload, raw)."""

    def __init__(self):
        self.b = bytearray()

    def feed(self, data):
        self.b += data
        out = []
        while True:
            i = self.b.find(b"$")
            if i < 0:
                self.b.clear()
                return out
            del self.b[:i]
            if len(self.b) < 3:
                return out
            kind, direction = bytes(self.b[1:2]), bytes(self.b[2:3])
            if kind == b"X":
                if len(self.b) < 8:
                    return out
                cmd, n = struct.unpack_from("<HH", self.b, 4)
                total = 9 + n
                if n > 4096:
                    del self.b[:1]
                    continue
                if len(self.b) < total:
                    return out
                out.append((2, direction, cmd, bytes(self.b[8:8 + n]), bytes(self.b[:total])))
            elif kind == b"M":
                if len(self.b) < 5:
                    return out
                n, cmd = self.b[3], self.b[4]
                total = 6 + n
                if len(self.b) < total:
                    return out
                out.append((1, direction, cmd, bytes(self.b[5:5 + n]), bytes(self.b[:total])))
            else:
                del self.b[:1]
                continue
            del self.b[:total]
