"""Query the Windows volume containing a benchmark directory, metadata only.

No disk reads/writes via the device handle. Does not output serial numbers.
"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
import json
from pathlib import Path
import shutil
import struct
import sys
from datetime import datetime


def info(folder):
    if sys.platform != "win32":
        raise OSError("Windows storage descriptors required")
    root=Path(folder).resolve().anchor
    if len(root)!=3 or root[1:]!=":\\":
        raise ValueError("local drive letter required")
    kernel=ct.WinDLL("kernel32",use_last_error=True)
    create=kernel.CreateFileW
    create.argtypes=[wt.LPCWSTR,wt.DWORD,wt.DWORD,ct.c_void_p,wt.DWORD,wt.DWORD,ct.c_void_p]
    create.restype=wt.HANDLE
    # Query descriptors with zero desired access. Share read, write and delete.
    handle=create("\\\\.\\"+root[:2],0,7,None,3,0,None)
    if handle==ct.c_void_p(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        def query(prop):
            request=struct.pack("<III",prop,0,0)
            out=ct.create_string_buffer(4096)
            length=wt.DWORD()
            if not kernel.DeviceIoControl(wt.HANDLE(handle),0x2D1400,request,
                    len(request),out,len(out),ct.byref(length),None):
                raise ct.WinError(ct.get_last_error())
            return out.raw[:length.value]

        device=query(0)
        offset=struct.unpack_from("<I",device,16)[0]
        product=device[offset:].split(b"\0",1)[0].decode("ascii","replace").strip() if offset else ""
        bus=struct.unpack_from("<I",device,28)[0]
        seek=bool(query(7)[8])
        trim=bool(query(8)[8])
    finally:
        kernel.CloseHandle(wt.HANDLE(handle))
    fs=ct.create_unicode_buffer(80)
    if not kernel.GetVolumeInformationW(root,None,0,None,None,None,fs,len(fs)):
        raise ct.WinError(ct.get_last_error())
    return dict(measured=datetime.now().astimezone().isoformat(timespec="seconds"),
                volume=root[:2],filesystem=fs.value,volume_bytes=shutil.disk_usage(root).total,
                product=product,bus_type=bus,incurs_seek_penalty=seek,trim_enabled=trim)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("directory",type=Path)
    data=info(parser.parse_args().directory)
    print(json.dumps(data,ensure_ascii=True,indent=2))
