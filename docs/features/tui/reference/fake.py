"""Invented data with the same fields as `hdock.core`. The real TUI does not use this file."""

from dataclasses import dataclass


@dataclass
class Row:
    id: str
    state: str
    created: str
    description: str
    image: str
    changed: str
    files: str
    modes: str = "light"


@dataclass(frozen=True)
class Image:
    tag: str
    built: str
    size: str
    outdated: bool = False
    modes: str = "light"


ENGAGEMENTS = [
    Row("dns-lab", "stopped", "2026-12-19 11:30", "Zone transfer practice",
        "hdock:light-2026.12.14", "4 days ago", "9, 310.4 KB"),
    Row("htb-academy", "stopped", "2026-12-20 16:05", "Nmap module", "hdock:light-2026.12.14",
        "3 days ago", "17, 2.8 MB"),
    Row("htb-box", "no container", "2026-12-22 09:03", "HTB machine", "hdock:light-2026.12.14",
        "1 day ago", "23, 4.1 MB"),
    Row("lab-demo", "running", "2026-12-24 10:12", "Network practice", "hdock:light-2026.12.24",
        "less than 1 hour ago", "14, 1.9 MB"),
    Row("lab-web", "stopped", "2026-12-23 18:44", "Web practice", "hdock:light-2026.12.23",
        "20 hours ago", "11, 1.2 MB"),
    Row("old-lab", "no workspace", "unknown", "", "unknown", "unknown", "unknown"),
    Row("prueba-tui", "stopped", "2026-12-24 13:20", "TUI test", "hdock:light-2026.12.24",
        "2 hours ago", "4, 2.1 KB"),
]  # fmt: skip

IMAGES = [
    Image("hdock:light-2026.12.24.2", "today 16:20", "684 MB"),
    Image("hdock:light-2026.12.24", "today 09:48", "684 MB"),
    Image("hdock:light-2026.12.23", "1 day ago", "683 MB"),
    Image("hdock:light-2026.12.14", "10 days ago", "679 MB", outdated=True),
]

# The names that `images.build` passes to `on_step`, in order.
STEPS = (
    "Downloading Kali",
    "Installing packages",
    "Removing capabilities from binaries",
    "Installing Powerlevel10k",
    "Configuring the shell",
)

OUTPUT = [
    "Unpacking zsh-syntax-highlighting …",
    "Unpacking libpcap0.8t64 …",
    "Unpacking nmap-common …",
    "Unpacking nmap …",
    "Unpacking bind9-dnsutils …",
    "Unpacking whois …",
    "Unpacking netcat-openbsd …",
    "Setting up ca-certificates …",
    "Setting up libpcap0.8t64 …",
    "Setting up nmap-common …",
    "Setting up nmap …",
]
