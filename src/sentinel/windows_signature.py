"""Ask Windows who signed an executable.

Publisher identity survives ordinary updates. A file hash does not, so a hash
pin stops working every time the publisher ships a new build.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path


_COMMON_NAME = b"2.5.4.3"
_ORGANIZATION = b"2.5.4.10"
_CERT_NAME_ATTR_TYPE = 3
_WTD_UI_NONE = 2
_WTD_REVOKE_NONE = 0
_WTD_REVOKE_WHOLECHAIN = 1
_WTD_CHOICE_FILE = 1
_WTD_STATEACTION_VERIFY = 1
_WTD_STATEACTION_CLOSE = 2
_WTD_REVOCATION_CHECK_CHAIN_EXCLUDE_ROOT = 0x80
# The revocation servers could not be reached. A revoked certificate has its
# own result and is never accepted.
_REVOCATION_UNAVAILABLE = {0x80092012, 0x80092013, 0x800B010E}


class _Guid(ctypes.Structure):
    _fields_ = [("data1", wintypes.DWORD), ("data2", wintypes.WORD),
                ("data3", wintypes.WORD), ("data4", ctypes.c_ubyte * 8)]


# WINTRUST_ACTION_GENERIC_VERIFY_V2
_VERIFY_V2 = _Guid(0x00AAC56B, 0xCD44, 0x11D0,
                   (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE))


class _FileInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("path", wintypes.LPCWSTR),
                ("handle", wintypes.HANDLE), ("subject", ctypes.c_void_p)]


class _TrustData(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("policy", ctypes.c_void_p), ("sip", ctypes.c_void_p),
        ("ui", wintypes.DWORD), ("revocation", wintypes.DWORD), ("choice", wintypes.DWORD),
        ("file", ctypes.POINTER(_FileInfo)), ("action", wintypes.DWORD),
        ("state", wintypes.HANDLE), ("url", wintypes.LPCWSTR), ("flags", wintypes.DWORD),
        ("context", wintypes.DWORD), ("settings", ctypes.c_void_p),
    ]


class _ProviderCertificate(ctypes.Structure):
    # Only the leading fields are read.
    _fields_ = [("size", wintypes.DWORD), ("certificate", ctypes.c_void_p)]


def signed_by(path: Path, publisher: str) -> bool:
    """True when Windows trusts the embedded signature and it names `publisher`."""
    try:
        trust = ctypes.WinDLL("wintrust")
        crypt = ctypes.WinDLL("crypt32")
    except (AttributeError, OSError):
        return False
    trust.WinVerifyTrust.argtypes = [wintypes.HWND, ctypes.POINTER(_Guid), ctypes.POINTER(_TrustData)]
    trust.WinVerifyTrust.restype = ctypes.c_long
    trust.WTHelperProvDataFromStateData.argtypes = [wintypes.HANDLE]
    trust.WTHelperProvDataFromStateData.restype = ctypes.c_void_p
    trust.WTHelperGetProvSignerFromChain.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    trust.WTHelperGetProvSignerFromChain.restype = ctypes.c_void_p
    trust.WTHelperGetProvCertFromChain.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    trust.WTHelperGetProvCertFromChain.restype = ctypes.POINTER(_ProviderCertificate)
    crypt.CertGetNameStringW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_char_p, wintypes.LPWSTR, wintypes.DWORD]
    crypt.CertGetNameStringW.restype = wintypes.DWORD

    for revocation in (_WTD_REVOKE_WHOLECHAIN, _WTD_REVOKE_NONE):
        file = _FileInfo(ctypes.sizeof(_FileInfo), str(path), None, None)
        data = _TrustData(
            size=ctypes.sizeof(_TrustData), ui=_WTD_UI_NONE, revocation=revocation,
            choice=_WTD_CHOICE_FILE, file=ctypes.pointer(file), action=_WTD_STATEACTION_VERIFY,
            flags=_WTD_REVOCATION_CHECK_CHAIN_EXCLUDE_ROOT if revocation else 0,
        )
        no_window = wintypes.HWND(-1)
        result = trust.WinVerifyTrust(no_window, ctypes.byref(_VERIFY_V2), ctypes.byref(data)) & 0xFFFFFFFF
        try:
            if result == 0:
                return _signer_names(trust, crypt, data.state) == (publisher, publisher)
        finally:
            data.action = _WTD_STATEACTION_CLOSE
            trust.WinVerifyTrust(no_window, ctypes.byref(_VERIFY_V2), ctypes.byref(data))
        if result not in _REVOCATION_UNAVAILABLE:
            return False
    return False


def _signer_names(trust, crypt, state) -> tuple[str, str]:
    """Common name and organization of the certificate that signed the file."""
    provider = trust.WTHelperProvDataFromStateData(state)
    signer = trust.WTHelperGetProvSignerFromChain(provider, 0, False, 0) if provider else None
    entry = trust.WTHelperGetProvCertFromChain(signer, 0) if signer else None
    if not entry:
        return "", ""
    names = []
    for attribute in (_COMMON_NAME, _ORGANIZATION):
        buffer = ctypes.create_unicode_buffer(256)
        crypt.CertGetNameStringW(entry.contents.certificate, _CERT_NAME_ATTR_TYPE, 0, attribute, buffer, 256)
        names.append(buffer.value)
    return names[0], names[1]
