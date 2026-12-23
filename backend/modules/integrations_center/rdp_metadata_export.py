"""Portable RDP metadata export without credentials or remote side effects."""
from .rdp_metadata_import import parse_rdp_address


def render_rdp(host: str, port: int) -> bytes:
    """Validate again; emit only a fixed allowlist of RDP settings."""
    endpoint = parse_rdp_address(host, separate_port=port)
    address = f"[{endpoint.host}]" if ":" in endpoint.host else endpoint.host
    lines = (
        f"full address:s:{address}:{endpoint.port}",
        "prompt for credentials:i:1",
        "authentication level:i:2",
        "enablecredsspsupport:i:1",
        "redirectclipboard:i:0",
        "redirectprinters:i:0",
        "drivestoredirect:s:",
    )
    return ("\r\n".join(lines) + "\r\n").encode("utf-16")
