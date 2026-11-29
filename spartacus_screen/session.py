"""Owning the screen while it shows something: mode switching and reconnects."""
import logging
import time

from . import protocol, usb

log = logging.getLogger("spartacus")


class DeviceLost(Exception):
    """The screen was unplugged (or reset) in the middle of a transfer."""


class ProtocolError(Exception):
    """The screen rejected a command or stopped acknowledging them."""


class Session:
    """Holds the USB device while streaming and reopens it after a replug."""

    def __init__(self, serial=None, batch=1):
        self.serial = serial
        self.ctx = None
        self.dev = None
        # With batch > 1 several 512-byte packets go into one USB transfer; on the
        # wire it is the same packet stream with less per-transfer overhead.
        # batch = 1 is exactly what the vendor software does.
        self.batch = max(1, int(batch))
        self.mode = None              # "image" or "zen": what the screen was last told to show
        self.silent_commands = 0     # commands in a row that got no acknowledgement

    # -- connection -----------------------------------------------------------
    def open(self):
        """Opens the screen. Raises usb.LibusbError / PermissionError when it cannot."""
        self.close()
        self.ctx = usb.Context()
        try:
            self.dev = usb.Device(self.ctx, protocol.VID, protocol.PID, self.serial)
        except BaseException:
            self.ctx.close()
            self.ctx = None
            raise
        self.silent_commands = 0
        log.debug("opened screen, serial %s", self.dev.serial)

    def close(self):
        if self.dev is not None:
            self.dev.close()
            self.dev = None
        if self.ctx is not None:
            self.ctx.close()
            self.ctx = None
        self.mode = None

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def _wait_for_device(self, retry_delay):
        while True:
            try:
                self.open()
                return
            except usb.LibusbError as e:      # not plugged in yet; permissions are not retried
                log.debug("screen not available yet: %s", e)
                time.sleep(retry_delay)

    # -- commands -------------------------------------------------------------
    def _command(self, command):
        """Sends one control command and checks the screen's acknowledgement.

        A missing acknowledgement is tolerated for a couple of commands (the
        vendor app never reads them); a refusal is an error.
        """
        if self.dev is None:
            self.open()
        try:
            self.dev.bulk_write(protocol.CMD_ENDPOINT, protocol.command_packet(command), protocol.CMD_TIMEOUT_MS)
            reply = self.dev.bulk_read(protocol.REPLY_ENDPOINT, protocol.REPLY_SIZE, protocol.REPLY_TIMEOUT_MS)
        except usb.LibusbError as e:
            self.close()
            raise DeviceLost(str(e)) from e
        if reply is None:
            self.silent_commands += 1
            if self.silent_commands >= 3:
                raise ProtocolError("the screen stopped acknowledging commands")
            log.warning("no acknowledgement for command %s", command[:1].hex())
        else:
            self.silent_commands = 0
            parsed = protocol.parse_reply(reply)
            if parsed is None:
                raise ProtocolError(f"malformed acknowledgement {bytes(reply).hex(' ')}")
            if parsed != (command[0], 0):
                raise ProtocolError("screen refused command %s: command %#04x, status %#04x"
                                    % (command[:1].hex(), parsed[0], parsed[1]))
            log.debug("command %s acknowledged", command[:1].hex())
        if command == protocol.CMD_ENTER_IMAGE_MODE:
            self.mode = "image"
        elif command == protocol.CMD_ENTER_ZEN_MODE:
            self.mode = "zen"

    def image_mode(self):
        self._command(protocol.CMD_ENTER_IMAGE_MODE)

    def zen(self):
        """The screen's own info page; it stops showing the image stream.

        Without sensor messages it keeps the last numbers it was given.
        """
        self._command(protocol.CMD_ENTER_ZEN_MODE)

    def send(self, jpeg):
        """Streams one JPEG frame, putting the screen into image mode when needed."""
        if self.mode != "image":
            self._command(protocol.CMD_ENTER_IMAGE_MODE)
        if len(jpeg) > protocol.MAX_IMAGE:
            raise ValueError(f"frame of {len(jpeg)} bytes exceeds the protocol limit {protocol.MAX_IMAGE}")
        packets = [protocol.start_packet(jpeg), *protocol.data_packets(jpeg), protocol.finish_packet()]
        try:
            for i in range(0, len(packets), self.batch):
                self.dev.bulk_write(protocol.IMAGE_ENDPOINT, b"".join(packets[i:i + self.batch]),
                                    protocol.IMAGE_TIMEOUT_MS)
        except usb.LibusbError as e:
            self.close()
            raise DeviceLost(str(e)) from e

    def send_sensors(self, packet):
        """One sensor message for zen mode; switches the screen to zen mode when needed."""
        if self.mode != "zen":
            self._command(protocol.CMD_ENTER_ZEN_MODE)
        self._command(packet)

    # -- streaming ------------------------------------------------------------
    def stream(self, frames, show, retry_delay=2.0, max_failures=3):
        """Shows `frames` ((data, delay) pairs) through `show` (send / send_sensors),
        surviving unplug/replug: a frame that failed is retried once the screen is back.

        Returns when the iterator ends. Raises DeviceLost after `max_failures`
        consecutive failures of the same frame; KeyboardInterrupt propagates.
        """
        for data, delay in frames:
            failures = 0
            while True:
                if self.dev is None:
                    self._wait_for_device(retry_delay)
                try:
                    show(data)
                    break
                except DeviceLost as e:
                    failures += 1
                    if failures >= max_failures:
                        raise
                    log.warning("screen lost (%s); retrying", e)
            if delay:
                time.sleep(delay)
