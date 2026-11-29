"""ctypes binding for libusb 1.0 — just the calls the screen driver needs.

No third-party packages: works with the system libusb (libusb-1.0.so.0).
"""
import ctypes
import ctypes.util

LIBUSB_NAMES = ("libusb-1.0.so.0", "libusb-1.0.so", "libusb-1.0.dylib", "libusb-1.0.dll")

LIBUSB_SUCCESS = 0
LIBUSB_ERROR_IO = -1
LIBUSB_ERROR_INVALID_PARAM = -2
LIBUSB_ERROR_ACCESS = -3
LIBUSB_ERROR_NO_DEVICE = -4
LIBUSB_ERROR_NOT_FOUND = -5
LIBUSB_ERROR_BUSY = -6
LIBUSB_ERROR_TIMEOUT = -7
LIBUSB_ERROR_OVERFLOW = -8
LIBUSB_ERROR_PIPE = -9
LIBUSB_ERROR_INTERRUPTED = -10
LIBUSB_ERROR_NO_MEM = -11
LIBUSB_ERROR_NOT_SUPPORTED = -12
LIBUSB_ERROR_OTHER = -13

ERROR_NAMES = {
    LIBUSB_ERROR_IO: "input/output error",
    LIBUSB_ERROR_INVALID_PARAM: "invalid parameter",
    LIBUSB_ERROR_ACCESS: "access denied (insufficient permissions)",
    LIBUSB_ERROR_NO_DEVICE: "no such device (it may have been disconnected)",
    LIBUSB_ERROR_NOT_FOUND: "entity not found",
    LIBUSB_ERROR_BUSY: "resource busy",
    LIBUSB_ERROR_TIMEOUT: "operation timed out",
    LIBUSB_ERROR_OVERFLOW: "overflow",
    LIBUSB_ERROR_PIPE: "pipe error (endpoint stalled)",
    LIBUSB_ERROR_INTERRUPTED: "system call interrupted",
    LIBUSB_ERROR_NO_MEM: "insufficient memory",
    LIBUSB_ERROR_NOT_SUPPORTED: "operation not supported",
    LIBUSB_ERROR_OTHER: "other error",
}


class LibusbError(OSError):
    def __init__(self, code, what):
        self.code = code
        super().__init__(f"{what}: {ERROR_NAMES.get(code, f'libusb error {code}')}")


class DeviceInfo:
    def __init__(self, serial, bcd_device, node):
        self.serial = serial
        self.bcd_device = bcd_device
        self.node = node


def firmware_version(bcd_device):
    """bcdDevice is binary-coded decimals: 0x0210 is version 2.10."""
    return f"{bcd_device >> 8}.{(bcd_device & 0xF0) >> 4}{bcd_device & 0x0F}"


class DeviceDescriptor(ctypes.Structure):
    _fields_ = [
        ("bLength", ctypes.c_uint8),
        ("bDescriptorType", ctypes.c_uint8),
        ("bcdUSB", ctypes.c_uint16),
        ("bDeviceClass", ctypes.c_uint8),
        ("bDeviceSubClass", ctypes.c_uint8),
        ("bDeviceProtocol", ctypes.c_uint8),
        ("bMaxPacketSize0", ctypes.c_uint8),
        ("idVendor", ctypes.c_uint16),
        ("idProduct", ctypes.c_uint16),
        ("bcdDevice", ctypes.c_uint16),
        ("iManufacturer", ctypes.c_uint8),
        ("iProduct", ctypes.c_uint8),
        ("iSerialNumber", ctypes.c_uint8),
        ("bNumConfigurations", ctypes.c_uint8),
    ]


assert ctypes.sizeof(DeviceDescriptor) == 18


class Context:
    """Owns the libusb context. One per process is enough."""

    def __init__(self):
        self.lib = None
        for name in LIBUSB_NAMES:
            try:
                self.lib = ctypes.CDLL(name)
                break
            except OSError:
                continue
        if self.lib is None:
            path = ctypes.util.find_library("usb-1.0")
            if path:
                self.lib = ctypes.CDLL(path)
        if self.lib is None:
            raise LibusbError(LIBUSB_ERROR_NOT_SUPPORTED, "libusb-1.0 not found (install libusb-1.0-0)")

        lib = self.lib
        lib.libusb_init.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        lib.libusb_init.restype = ctypes.c_int
        lib.libusb_exit.argtypes = [ctypes.c_void_p]
        lib.libusb_exit.restype = None
        lib.libusb_get_device_list.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))]
        lib.libusb_get_device_list.restype = ctypes.c_ssize_t
        lib.libusb_free_device_list.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_int]
        lib.libusb_free_device_list.restype = None
        lib.libusb_ref_device.argtypes = [ctypes.c_void_p]
        lib.libusb_ref_device.restype = ctypes.c_void_p
        lib.libusb_get_device.argtypes = [ctypes.c_void_p]
        lib.libusb_get_device.restype = ctypes.c_void_p
        lib.libusb_get_bus_number.argtypes = [ctypes.c_void_p]
        lib.libusb_get_bus_number.restype = ctypes.c_uint8
        lib.libusb_get_device_address.argtypes = [ctypes.c_void_p]
        lib.libusb_get_device_address.restype = ctypes.c_uint8
        lib.libusb_get_device_descriptor.argtypes = [ctypes.c_void_p, ctypes.POINTER(DeviceDescriptor)]
        lib.libusb_get_device_descriptor.restype = ctypes.c_int
        lib.libusb_open.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        lib.libusb_open.restype = ctypes.c_int
        lib.libusb_open_device_with_vid_pid.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16]
        lib.libusb_open_device_with_vid_pid.restype = ctypes.c_void_p
        lib.libusb_close.argtypes = [ctypes.c_void_p]
        lib.libusb_close.restype = None
        lib.libusb_get_string_descriptor_ascii.argtypes = [ctypes.c_void_p, ctypes.c_uint8, ctypes.c_void_p, ctypes.c_int]
        lib.libusb_get_string_descriptor_ascii.restype = ctypes.c_int
        lib.libusb_claim_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.libusb_claim_interface.restype = ctypes.c_int
        lib.libusb_release_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.libusb_release_interface.restype = ctypes.c_int
        lib.libusb_set_auto_detach_kernel_driver.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.libusb_set_auto_detach_kernel_driver.restype = ctypes.c_int
        lib.libusb_kernel_driver_active.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.libusb_kernel_driver_active.restype = ctypes.c_int
        lib.libusb_clear_halt.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
        lib.libusb_clear_halt.restype = ctypes.c_int
        lib.libusb_bulk_transfer.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_void_p, ctypes.c_int,
                                             ctypes.POINTER(ctypes.c_int), ctypes.c_uint]
        lib.libusb_bulk_transfer.restype = ctypes.c_int

        self.handle = ctypes.c_void_p()
        code = lib.libusb_init(ctypes.byref(self.handle))
        if code != LIBUSB_SUCCESS:
            raise LibusbError(code, "libusb_init failed")

    def close(self):
        if self.handle:
            self.lib.libusb_exit(self.handle)
            self.handle = ctypes.c_void_p()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _attached(self, vid, pid):
        """Yields (device, descriptor) for matching attached devices, in enumeration order."""
        lib = self.lib
        listing = ctypes.POINTER(ctypes.c_void_p)()
        count = lib.libusb_get_device_list(self.handle, ctypes.byref(listing))
        if count < 0:
            raise LibusbError(count, "libusb_get_device_list")
        try:
            for i in range(count):
                dev = listing[i]
                desc = DeviceDescriptor()
                if dev and lib.libusb_get_device_descriptor(dev, ctypes.byref(desc)) == 0:
                    if desc.idVendor == vid and desc.idProduct == pid:
                        yield dev, desc
        finally:
            lib.libusb_free_device_list(listing, 1)

    def _node(self, dev):
        return "/dev/bus/usb/{:03d}/{:03d}".format(
            self.lib.libusb_get_bus_number(dev), self.lib.libusb_get_device_address(dev))

    def list_devices(self, vid, pid):
        """[DeviceInfo] for matching devices; serial is None when the device cannot be opened."""
        found = []
        for dev, desc in self._attached(vid, pid):
            info = DeviceInfo(None, desc.bcdDevice, self._node(dev))
            handle = ctypes.c_void_p()
            if self.lib.libusb_open(dev, ctypes.byref(handle)) == 0:
                try:
                    info.serial = self._read_serial(handle, desc.iSerialNumber)
                finally:
                    self.lib.libusb_close(handle)
            found.append(info)
        return found

    def open(self, vid, pid, serial=None):
        """Open the device with this vid:pid (and serial, if given); returns (handle, descriptor)."""
        lib = self.lib
        seen = None
        for dev, desc in self._attached(vid, pid):
            seen = self._node(dev)
            handle = ctypes.c_void_p()
            if lib.libusb_open(dev, ctypes.byref(handle)) != 0:
                continue
            # the handle keeps the device alive after the device list is freed
            if serial is None or self._read_serial(handle, desc.iSerialNumber) == serial:
                return handle, desc
            lib.libusb_close(handle)
        if seen is None:
            raise LibusbError(LIBUSB_ERROR_NO_DEVICE, f"device {vid:04x}:{pid:04x} is not connected")
        if serial is not None and not any(i.serial == serial for i in self.list_devices(vid, pid)):
            raise LibusbError(LIBUSB_ERROR_NO_DEVICE, f"device {vid:04x}:{pid:04x} serial {serial} is not connected")
        raise PermissionError(f"{seen} is not writable by this user (see install.sh for the udev rule)")

    def _read_serial(self, handle, index):
        if not index:
            return None
        buf = ctypes.create_string_buffer(256)
        n = self.lib.libusb_get_string_descriptor_ascii(handle, index, buf, len(buf) - 1)
        if n <= 0:
            return None
        return buf.value.decode("ascii", "replace")


class Device:
    """An opened USB device with interface 0 claimed."""

    INTERFACE = 0

    def __init__(self, context, vid, pid, serial=None):
        self.ctx = context
        self._claimed = False
        lib = context.lib
        self.handle, desc = context.open(vid, pid, serial)
        self.serial = context._read_serial(self.handle, desc.iSerialNumber)
        self.bcd_device = desc.bcdDevice

        # harmless where no kernel driver is bound; required on systems that bind one
        lib.libusb_set_auto_detach_kernel_driver(self.handle, self.INTERFACE)
        code = lib.libusb_claim_interface(self.handle, self.INTERFACE)
        if code != LIBUSB_SUCCESS:
            lib.libusb_close(self.handle)
            self.handle = ctypes.c_void_p()
            raise LibusbError(code, "claim_interface(0) failed (is another program using the screen?)")
        self._claimed = True

    def close(self):
        if self.handle:
            if self._claimed:
                self.ctx.lib.libusb_release_interface(self.handle, self.INTERFACE)
                self._claimed = False
            self.ctx.lib.libusb_close(self.handle)
            self.handle = ctypes.c_void_p()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def bulk_write(self, endpoint, data, timeout_ms):
        buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(bytes(data))
        transferred = ctypes.c_int(0)
        code = self.ctx.lib.libusb_bulk_transfer(
            self.handle, endpoint, ctypes.cast(buf, ctypes.c_void_p), len(data),
            ctypes.byref(transferred), int(timeout_ms))
        if code != LIBUSB_SUCCESS and not (code in (LIBUSB_ERROR_INTERRUPTED, LIBUSB_ERROR_TIMEOUT) and transferred.value > 0):
            raise LibusbError(code, f"bulk write to endpoint 0x{endpoint:02x} failed")
        return transferred.value

    def bulk_read(self, endpoint, length, timeout_ms):
        buf = ctypes.create_string_buffer(length)
        got = ctypes.c_int(0)
        code = self.ctx.lib.libusb_bulk_transfer(
            self.handle, endpoint, ctypes.cast(buf, ctypes.c_void_p), int(length),
            ctypes.byref(got), int(timeout_ms))
        if code in (LIBUSB_ERROR_TIMEOUT, LIBUSB_ERROR_PIPE) and got.value == 0:
            return None if code == LIBUSB_ERROR_TIMEOUT else b""
        if code != LIBUSB_SUCCESS and not (code == LIBUSB_ERROR_INTERRUPTED and got.value > 0):
            raise LibusbError(code, f"bulk read from endpoint 0x{endpoint:02x} failed")
        return buf.raw[:got.value]
