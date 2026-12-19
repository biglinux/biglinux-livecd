#!/usr/bin/env python3
"""Gives the later jobs the filesystem names they compare against.

From kpmcore 26.12 on, the partition module of Calamares 3.4.2 records in each
partition's "fs" and "fsName" the name kpmcore shows, translated into the
installer's language: "Btrfs", "FAT32", "Swap do Linux". The fstab, grubcfg,
initcpiocfg, bootloader and mount jobs compare those fields with untranslated
names: given "Btrfs", fstab leaves out the subvolume lines of the root.
"""

from __future__ import annotations

import gettext
from pathlib import Path

import libcalamares

LOCALE_DIRECTORY = Path("/usr/share/locale")

# Each name kpmcore 26.12 translates in the "@item filesystem name" context,
# with the name Calamares recorded before: FileSystem::untranslatedNameForType,
# except ReiserFS, which Calamares' untranslatedFS() spells "reiserfs".
UNTRANSLATED_NAMES = {
    "unknown": "unknown",
    "extended": "extended",
    "ext2": "ext2",
    "ext3": "ext3",
    "ext4": "ext4",
    "Linux swap": "linuxswap",
    "FreeBSD swap": "freebsdswap",
    "FAT16": "fat16",
    "FAT32": "fat32",
    "NTFS": "ntfs",
    "ReiserFS": "reiserfs",
    "Reiser4": "reiser4",
    "XFS": "xfs",
    "JFS": "jfs",
    "HFS": "hfs",
    "HFS Plus": "hfsplus",
    "UFS": "ufs",
    "unformatted": "unformatted",
    "Btrfs": "btrfs",
    "HPFS": "hpfs",
    "LUKS": "luks",
    "OCFS2": "ocfs2",
    "ZFS": "zfs",
    "exFAT": "exfat",
    "NILFS2": "nilfs2",
    "LVM PV": "lvm2 pv",
    "F2FS": "f2fs",
    "UDF": "udf",
    "ISO 9660": "iso9660",
    "LUKS 2": "luks2",
    "FAT12": "fat12",
    "linux_raid_member": "linux_raid_member",
    "BitLocker": "bitlocker",
    "APFS": "apfs",
    "MINIX": "minix",
    "Bcachefs": "bcachefs",
}


def pretty_name() -> str:
    return "Naming the filesystems for the installation jobs"


def untranslated_names() -> dict[str, str]:
    """Map every name kpmcore can record, in any of its languages."""
    names = {name: name for name in UNTRANSLATED_NAMES.values()}
    names.update(UNTRANSLATED_NAMES)
    for catalog in sorted(LOCALE_DIRECTORY.glob("*/LC_MESSAGES/kpmcore.mo")):
        with catalog.open("rb") as catalog_file:
            translation = gettext.GNUTranslations(catalog_file)
        for name, untranslated in UNTRANSLATED_NAMES.items():
            shown = translation.pgettext("@item filesystem name", name)
            names.setdefault(shown, untranslated)
    return names


def run() -> None:
    names = untranslated_names()
    partitions = libcalamares.globalstorage.value("partitions") or []
    for partition in partitions:
        for field in ("fs", "fsName"):
            partition[field] = names.get(partition[field], partition[field])
        # Calamares converts a Python int back to a signed 64-bit value, which
        # GPT attribute bit 63 (set on Windows recovery partitions) overflows.
        # The same bits as a signed value read back unchanged as unsigned.
        if partition.get("partattrs", 0) >= 1 << 63:
            partition["partattrs"] -= 1 << 64
    libcalamares.globalstorage.insert("partitions", partitions)
