# biglinux-livecd

BigLinux live-session setup and Calamares installer integration.

This package is what runs between powering on the live media and having an
installed system: it starts the live desktop, offers a wizard to pick language,
keyboard and appearance before that desktop appears, and carries those choices
into the installation performed by Calamares.

## What the package provides

**Live session bootstrap.** `startbiglive` prepares the display manager and the
monitor layout, runs the setup wizard and then hands over to the desktop
session. `livecd-tweaks` applies the tweaks a live session needs before the user
arrives, including the ones requested through kernel arguments.

**Setup wizard** (`/usr/share/biglinux/livecd`, GTK4 and libadwaita). Choices are
written to `/tmp` under the names listed in `usr/lib/biglinux-livecd/live-state`,
which is the single place that maps a setting to its file. Calamares copies them
into `/etc/big-default-config` so the installed system starts as the live session
was left.

**Installer integration.** `calamares-biglinux` is the wrapper that launches
Calamares with the right profile and environment, and
`/usr/share/biglinux/calamares` is the GTK wizard that collects the installation
options before it starts.

**Programs added in the live session.** Calamares unpacks only the ISO images,
so what pacman installed or upgraded in the live session would not reach the
disk. When there is any, the wizard's first screen offers to keep it, checked.
The `shellprocess@live_packages` step after `packages` then runs
[`live-packages`](biglinux-livecd/usr/lib/biglinux-livecd/live-packages): it
rebuilds each package from the live files and the local pacman database and
installs it with `pacman --sysroot`, offline, at the same version, with its
scriptlet and hooks run on the target. A package it cannot rebuild or install
that way comes from the repositories. Drivers from the ISO's mhwd repository are
left to the driver step.

**Secure Boot.** An ISO built with Secure Boot starts through shim and the
signed GRUB of `big-secureboot-live`, and its image carries `big-secureboot`.
After the boot loader step,
[`secureboot-install`](biglinux-livecd/usr/lib/biglinux-livecd/secureboot-install)
runs `big-secureboot enable` in the target when the firmware has Secure Boot
on, so the installed system starts through the same chain. The key is
normally enrolled already, when the live session first started; where it is
not, `enable` asks MokManager for it at the first boot. With Secure Boot off it
removes `big-secureboot` from the target, without the scriptlet that would take
out the loaders of another BigLinux on the same EFI system partition.

**Full firmware variable store.** Firmware with no room left refuses the boot
entry, and `grub-install` then fails after it has written every file. Two steps
keep the installation going:

- [`free-efi-variables`](biglinux-livecd/usr/lib/biglinux-livecd/free-efi-variables)
  runs before the boot loader step. With less than 8 KiB available it moves the
  crash dumps of old Linux kernels, the usual cause, to
  `/var/lib/systemd/pstore` in the target.
- [`shims/grub-install`](biglinux-livecd/usr/lib/biglinux-livecd/shims/grub-install)
  is what `bootloader.conf` runs. When the EFI installation still fails it
  installs again without the entry and leaves a marker that makes the last page
  of BigLinux and BigCommunity point to the computer's boot menu. The computer
  can then start from `EFI/BOOT/BOOTX64.EFI`, if the firmware picks that disk.

With Secure Boot on, `big-secureboot enable` also goes on without its entry, but
only with the key enrolled and its chain in `EFI/BOOT`; `secureboot-install`
then leaves the same marker.

`mount.conf` binds the shim and the marker's directory into the target.

**Calamares profiles** for the three products built from this base — `biglinux`,
`bigcommunity` and `xivastudio` — each with its own `settings.conf`, module
configuration and branding.

**Calamares modules** under `usr/lib/calamares/modules`:

| Module | Purpose |
|---|---|
| `btrfs-fix` | Applies the Btrfs layout and mount options the installed system expects |
| `filesystem-names` | Gives the later jobs the untranslated filesystem names (`btrfs`, `fat32`) that kpmcore 26.12 replaced with translated display names |
| `grubcfg-fix` | Adjusts the generated GRUB configuration |
| `luks-pbkdf` | Lowers the Argon2id cost of the volume GRUB unlocks, so the passphrase prompt answers quickly |

## Configuration storage

The wizard writes state files to `/tmp` during the live session. On install,
`biglinux-install-setup.sh` copies them into `/etc/big-default-config/`, renaming
each one. A missing file means "not selected": `copy_live_config` skips it.

| Live session | Installed system | Description |
|---|---|---|
| `/tmp/big_language` | applied directly | System locale (for example, `pt_BR`) |
| `/tmp/big_keyboard` | `kxkbrc`, `fcitx5/` | Keyboard model and layout |
| `/tmp/big_desktop_theme` | `theme` | Selected visual theme |
| `/tmp/big_desktop_changed` | `desktop` | Desktop layout preset |
| `/tmp/big_gnome_layout` | `gnome-layout` | GNOME layout preset |
| `/tmp/big_gnome_settings` | `gnome-settings` | GNOME dconf settings |

`/run/biglinux-live/` is a different directory, used only by the Calamares and
integrity helpers — not for the wizard's choices.

When the wizard finishes, it also copies these files, the timezone and the
boot media's volume UUID into `~/.local/state/biglinux-livecd/setup.json`. The
UUID is the ISO's build time, so it changes with every ISO build. On persistent
media the home survives the reboot, so the next boot asks whether to reuse that
setup before the wizard starts, and recommends setting up again when the UUID
shows another ISO build. Reusing writes the files back to `/tmp` and applies the
locale, timezone and keyboard again, so Calamares reads them as usual. After an
ISO change the same question offers to remove the system layers older builds
left in `@sys`, unchecked, since another edition sharing the drive keeps its
own there; the running layer and the home are untouched.

With persistent storage, `~/.cache` is a tmpfs:
[`volatile-cache`](biglinux-livecd/usr/lib/biglinux-livecd/volatile-cache)
mounts it from a `user@.service` drop-in, before the user's first process, so
caches never take the drive's space or flash.

The names and the safe write live in
[`live-state`](biglinux-livecd/usr/lib/biglinux-livecd/live-state) for the shell
scripts and in
[`services.py`](biglinux-livecd/usr/share/biglinux/livecd/services.py) for the
wizard;
[`biglinux-install-setup.sh`](biglinux-livecd/usr/bin/biglinux-install-setup.sh)
validates each file before copying it into the installed system.

## Live profiles

The active profile is named in `/etc/biglinux-livecd/profile`, which must be a
regular root-owned file. `resolve-profile` reads it and returns the profile
directory, preferring `/etc/biglinux-livecd/calamares-profiles` over the ones
shipped in `/usr/share/biglinux/calamares-profiles`, so an image can override a
profile without replacing this package. Without the marker the profile is
`biglinux`.

## Kernel arguments

Recognised on the live media's boot line:

| Argument | Effect |
|---|---|
| `biglinux.bootcmd=<command>` | Skips the normal flow. Accepts `only-calamares`, `boot-in-plasma`, `only-konsole`, `calamares_polkit` and `konsole` |
| `driver=nonfree` | Installs the runtime mkinitcpio shim for proprietary drivers |
| `driver=free` | Disables proprietary driver detection |
| `wayland` | No effect; the boot entries still pass it |
| `sshenable` | Enables the live SSH server for recovery |

These arguments are dropped from the command line written to the installed
system, so a choice made to get through the live session is not inherited.

### sshenable

Useful when a machine cannot be operated locally — a failing boot, or a display
that does not come up. It sets a temporary password on the existing UID 1000
user, whose name is read from `/etc/passwd` and is usually `biglinux`, and adds a
runtime drop-in to `sshd_config` allowing password authentication for that user
only. The password is `big`, `PermitRootLogin` stays `no`, and no account is
created or otherwise modified.

```bash
ssh <live-user>@<live-address>
```

The password is public, so this is for a trusted local network and never for a
machine reachable from the Internet. Everything is in effect only while the live
session runs: reboot without the argument and nothing remains, and nothing is
written to the installed system.

## Repository layout

```
biglinux-livecd/         files installed on the system, mirroring their paths
  locale/                gettext catalogs, compiled at package time
  usr/bin/               live session entry points and installer wrappers
  usr/lib/biglinux-livecd/   shared shell helpers: kernel-options, live-state
  usr/lib/calamares/modules/ Calamares job modules
  usr/share/biglinux/livecd/     setup wizard
  usr/share/biglinux/calamares/  installer wizard
  usr/share/biglinux/calamares-profiles/  per-product Calamares profiles,
                                         each with its own QML branding
pkgbuild/                PKGBUILD and install scriptlet
tests/                   test suite
```

## Development

Requires an Arch or Manjaro based system, Python 3.11 or newer, and GTK4 with
libadwaita.

```bash
python -m pytest tests/      # test suite
ruff check                   # lint
ruff format --check          # formatting
```

All three pass on a clean checkout, so a failure means the change under review.

The test suite is the quality gate. Besides covering behaviour, it type-checks
the Calamares modules and the two wizards by running `mypy` against each entry
point in the isolation Calamares itself uses — a plugin is loaded as a standalone
module named `main`, so checking them together reports false duplicates. Adding a
module means adding it to the list in `tests/test_mypy_plugins.py`; a test fails
if an entry point is left out.

Shell scripts are checked with `shellcheck` and `shfmt -d`, syntax-checked with
the interpreter each one declares — most are `bash`, a few are POSIX `sh`.

Building the package:

```bash
cd pkgbuild
makepkg -si
```

`makepkg` builds from the published git repository, not from the working tree.
To try local changes, copy them into a live session or install the built package
over an existing one.

## Translations

Sources are the `.po` files in `biglinux-livecd/locale`, compiled by the PKGBUILD
into `/usr/share/locale`. `msgfmt --check-format` runs during the build, so a
catalog whose placeholders do not match its source fails the package rather than
the running program.

## License

GPL-3.0-only, with CC0-1.0 material. See [LICENSE](LICENSE).
