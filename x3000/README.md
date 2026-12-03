# GL.iNet GL-X3000 (Spitz AX) — vanilla OpenWrt build

A working OpenWrt 25.12 image for the GL.iNet GL-X3000 (Spitz AX),
including the kernel and userspace pieces needed to drive the
Quectel RM520N-GL 5G modem on the mainline `mhi_pci_generic` +
`mhi_wwan_mbim` path with no proprietary out-of-tree bits, with
ModemManager owning the data plane.

## Why this fork exists

The GL.iNet stock firmware ships an old OpenWrt 21.02 + kernel 5.4
+ a vendor-patched `pcie_mhi` driver that's never been upstreamed.
Vanilla OpenWrt 25.12 (kernel 6.12) supports the rest of the device
out of the box but needs four small fixes before the modem actually
comes up, stays up under load, and lets us keep using our own AT
helpers alongside ModemManager:

1. **`mhi_pci_generic` doesn't recognise the RM520N-GL's PCI ID.**
   Quectel's silicon variant in this device reports the Qualcomm
   vendor ID + a Qualcomm subvendor ID (0x17cb / 0x0308 / 0x17cb /
   0x5201) instead of Quectel's own. Mainline `mhi_pci_generic`
   doesn't list that combination, so the modem never enumerates as
   an MHI device. We carry a 12-line kernel patch under
   `target/linux/generic/pending-6.12/gl-x3000-quectel-pci-id.patch`
   that adds it.

2. **PCIe runtime PM breaks MHI, at both ends of the link.**
   - *Root port.* When the root port is allowed to take the modem into
     D3hot during early MHI bring-up, the doorbell write that follows
     arrives mid-link-retrain, the modem firmware sees a malformed TLP
     and resets, and the host gets stuck spinning on `[14] CmpltTO`
     AER interrupts. Only a host reboot recovers, and a sysfs write
     from userspace lands too late. We pin `pcie_port_pm=off` in the
     chosen bootargs (`target/linux/mediatek/dts/mt7981a-glinet-gl-x3000-xe3000-common.dtsi`)
     so the kernel never tries to take the link down.
   - *Endpoint.* `pcie_port_pm=off` does not cover the modem's own PCI
     function. `mhi_pci_generic` enables runtime PM on it once the
     modem reaches mission mode and autosuspends it to D3hot after 2 s
     idle. The board has no wake GPIO for it, so the data path can
     stall while ModemManager still reports the bearer connected (#10).
     `/etc/hotplug.d/wwan/10-mhi-runtime-pm` writes `on` to the
     endpoint's `power/control` whenever the modem's wwan ports
     appear, which also covers the driver recovering a crashed modem.
     Check: `cat /sys/bus/pci/devices/0000:01:00.0/power/control` says
     `on` and `dmesg` has no `PME# enabled` lines.

3. **ModemManager has no port blacklist without udev.** OpenWrt's
   ModemManager package is built with `-Dudev=false` and gets its
   port discovery via `/etc/hotplug.d/{tty,net,wwan}/25-modemmanager-*`
   shell scripts that call `mmcli --report-kernel-event`. There's no
   equivalent of udev's `ID_MM_DEVICE_IGNORE` blacklist in this
   build, so MM grabs every tty it sees — including the RM520N's
   USB-side `/dev/ttyUSB[0-3]` (DIAG/NMEA/AT/AT2), which our
   `quectel-5g-tools` helpers (`5g-info`, `5g-monitor`, `5g-lock`,
   `5g-led-bars`) need to talk raw AT to. We patch the tty hotplug
   script via `x3000/patches/0001-modemmanager-tty-honour-ignore-tty.patch`
   to honour an `/etc/modemmanager/ignore-tty` allow-list (shipped
   by `quectel-5g-tools`) so MM keeps managing only the MHI control
   surface (`/dev/wwan0at0`, `/dev/wwan0mbim0`).

4. **curl autodetects the brotli we keep around for android-tools.**
   `android-tools` pulls libbrotli into staging, OpenWrt's curl
   Makefile has no DEPENDS line for it, and curl's configure happily
   links libcurl against `libbrotlidec.so.1` if it sees the headers
   — which trips the install-time `.so` sanity check with
   _"Package libcurl is missing dependencies"_. Patched via
   `x3000/patches/0002-curl-disable-brotli-autodetect.patch` to pass
   `--without-brotli` explicitly.

## What's different from a stock OpenWrt 25.12 build

Six commits on top of upstream `openwrt-25.12`:

  * `mhi_pci_generic: claim Quectel RM520N-GL with Qualcomm subvendor IDs`
    (fix 1 above)
  * `mediatek: glinet gl-x3000: disable PCIe runtime PM`
    (fix 2)
  * `x3000: patch MM's tty hotplug to honour /etc/modemmanager/ignore-tty`
    (fix 3) and `x3000: patch curl to build --without-brotli` (fix 4):
    each adds one patch file under `x3000/patches/`, so they cherry-pick
    on their own
  * `x3000: build tooling, image variants and package selection` —
    everything under `x3000/` that prepares and builds the image, and
    applies those patches
  * `x3000: public apk feed and release.sh (#7)` — the signed kmods +
    custom packages feed and the release tooling (see "Installing
    kernel modules and our packages")

The build config leaves out the LuCI attended-sysupgrade app: its
server builds from upstream and would drop everything listed here.

It adds:

  * **ModemManager + libmm-glib + dbus + luci-proto-modemmanager.**
    MM owns the data plane: connect/reconnect, PIN unlock, signal
    monitoring, RAT change handling, carrier-side disconnect
    recovery. Replaces a previous DIY approach (umbim + a custom
    `mbim-watchdog`) that couldn't reliably catch silent idle-timer
    drops on this firmware.
  * **adb + fastboot** (nmeum/android-tools 35.0.2 with a small patch
    fixing the libusb claim bug for non-contiguous USB interface
    numbers — the RM520N publishes interfaces 0,1,2,3,5 and the
    upstream client iterates by array index).
  * **qfirehose** ([nippynetworks/qfirehose](https://github.com/nippynetworks/qfirehose)
    1.4.17 packaged for OpenWrt; available on the device for one-off
    modem firmware flashes, not used at runtime).
  * **quectel-5g-tools** (Lua AT helpers `5g-info`, `5g-monitor`,
    `5g-lock`, `modem-debug` reading `/dev/ttyUSB2`; the `5g-led-bars`
    procd daemon driving the panel signal LEDs from PCC/SCC NR-RSRP;
    a Prometheus collector; the `/etc/modemmanager/ignore-tty`
    config telling our patched MM hotplug script which tty ports
    to leave alone).
  * **luci-app-modemctl** (#16; [vjt/luci-app-modemctl](https://github.com/vjt/luci-app-modemctl),
    our fork of [rbflurry/luci-app-modemctl](https://github.com/rbflurry/luci-app-modemctl)):
    a LuCI *Modem* menu for SMS, SIM slot switching with per-slot APN
    and TTL / hop-limit override, band and mode locking, and cell info,
    all through ModemManager. Its cell scan (`AT+QSCAN`) goes through
    the `quectel-5g-tools` port lock and pauses `5g-led-bars` and
    `5g-watchdog` while it runs. Its Bands page goes through
    `quectel-5g-tools`' `5g-lock --lte-bands= --nr-bands=`, which sets
    bands through ModemManager, keeps them in `/etc/config/quectel` with
    the cell lock, restores both at boot, and refuses a band list that
    leaves a locked cell out.
  * **pciutils + usbutils** (lspci / lsusb baked in for diagnosing
    modem PCIe / USB topology).
  * **libmbim + mbim-utils**: pulled in by ModemManager and kept
    available for diagnostics (`mbimcli`, `mbim-proxy`).
  * **speedtest-go**, **wifi-dethrash-collector**.
  * **telegraf-full** — *private variant only*. Useful if you've got
    a metrics endpoint to push to. Toggled in `x3000/config.private`;
    the public variant explicitly unsets both `telegraf` and
    `telegraf-full`.
  * **procps-ng-ps**: real `ps` replacing busybox's stub, swapped in
    via the OpenWrt alternatives system at `/bin/ps`.
  * **microSD support**: `kmod-usb-storage(-uas)`, vfat/ext4/exfat and
    `block-mount`, plus `fdisk`, `e2fsprogs`, `dosfstools` and the exfat
    tools. The slot sits behind an internal USB-SD bridge, so no DTS
    work is needed.
  * **kmod-tun** (OpenVPN and other tun-based VPNs work out of the box)
    and **kmod-tcp-bbr**.
  * Admin and diagnostics tools: `htop`, `vim-full`, `tcpdump`,
    `strace`, `rsync`, `tmux`, `iperf3`, `iftop`, `bind-dig`,
    `ip-full`, `ethtool`, `curl`; `dnsmasq-full`; full `wpad`; the
    Prometheus node exporter with its netstat/openwrt/wifi collectors.
  * **Every other kernel module, built but not installed**
    (`CONFIG_ALL_KMODS=y`), so the feed carries the full set for this
    kernel.

## Hardware

| Field | Value |
|---|---|
| Device | GL.iNet GL-X3000 (Spitz AX) |
| SoC | MediaTek MT7981A |
| Wi-Fi | MT7976 (2.4 GHz + 5 GHz) |
| Modem | Quectel RM520N-GL (5G NR Sub-6) over PCIe MHI |
| Storage | 8 GB eMMC |
| RAM | 1 GB DDR4 |

## Prerequisites (build host)

  * Linux x86_64 (build also works on aarch64; see below)
  * ~25 GB free disk for the build tree, dl/, build_dir/ and staging_dir/
  * 8+ GB RAM (toolchain build needs ~6 GB peak, android-tools' BoringSSL
    + fmt are also memory-hungry)
  * The standard OpenWrt build dependencies — see
    https://openwrt.org/docs/guide-developer/toolchain/install-buildsystem
    On Debian/Ubuntu:
    ```
    sudo apt install build-essential clang flex bison g++ gawk \
        gcc-multilib g++-multilib gettext git libncurses-dev libssl-dev \
        python3-distutils rsync unzip zlib1g-dev file wget
    ```
  * `golang` (≥ 1.21) on **aarch64** hosts only — the in-tree
    `golang-bootstrap` doesn't compile on arm64. On x86_64 you can leave
    `CONFIG_GOLANG_BUILD_BOOTSTRAP=y` and skip this step.

## Build

The build kit produces two variants, selected by argument to
`prepare.sh` (or `build.sh`, the one-shot driver):

  * **`public`** — clean image suitable for anyone with the same
    hardware. Hardware enablement, the custom packages above, no
    private overlay, no telegraf.

  * **`private`** — same image plus your own per-builder rootfs
    overlay at `x3000/files-private/`, plus `telegraf-full`.
    `files-private/`'s contents are gitignored, so each builder's
    private bits stay local and out of the public repo. See
    "Adding your own private overlay" below.

```
git clone https://github.com/vjt/openwrt-glinet-x3000.git
cd openwrt-glinet-x3000

# One-shot: prepare + make + relocate output to bin-x3000-<variant>/
./x3000/build.sh public           # public image
./x3000/build.sh private          # your-own-overlay image
./x3000/build.sh public -- V=s    # forward extra args to make

# Or step-by-step (artifacts land in bin/ — overwritten on every build):
./x3000/prepare.sh public
make -j$(nproc)
```

`prepare.sh` is idempotent — re-run it any time `x3000/custom-feeds.txt`
changes (e.g. you bumped a custom package) or you switch variants and
it will refresh the clones, refresh the symlinks under `feeds-local/`,
recompose `.config` from `x3000/config.common + x3000/config.<variant>`,
and recompose `files/` from `x3000/files-common/ + x3000/files-<variant>/`.
The active variant is recorded in `.x3000-variant`.

`--release <tag>` (e.g. `./x3000/build.sh public --release jeeves-r9`)
is the maintainers' release mode: it needs the feed signing key, wipes
the output dirs before building and points the image at our apk feed.
You don't need it for your own builds — see "Cutting a release" below.

After `build.sh` finishes the artifacts land under

```
bin-x3000-<variant>/
├── openwrt-mediatek-filogic-glinet_gl-x3000-squashfs-sysupgrade.bin
├── openwrt-mediatek-filogic-glinet_gl-x3000-squashfs-factory.bin
├── openwrt-mediatek-filogic-glinet_gl-x3000.manifest
└── …
```

(Plain `make` without `BIN_DIR=` writes to the default `bin/`, which
gets overwritten by the next build of the other variant — use
`build.sh` if you want both variants to coexist on disk.)

Use `sysupgrade.bin` for an in-place upgrade from a router that's
already running OpenWrt; use `factory.bin` only via stock recovery
mode. The GL.iNet stock U-Boot rejects factory headers via the web
UI — it expects a sysupgrade-style image even on the first flash —
so plan accordingly.

## Adding your own private overlay

The `private` variant has three per-builder slots, all gitignored,
so populating them doesn't pollute the upstream tree:

| Slot | Purpose |
|---|---|
| `x3000/files-private/` | rootfs files (CAs, configs, …) |
| `x3000/custom-feeds.private.local` | extra package repos |
| `x3000/config.private.local` | extra `CONFIG_PACKAGE_…` selections |

### Rootfs files: `x3000/files-private/`

Drop anything here that should ship inside the rootfs of your private
build. Layout mirrors the device's rootfs path; permissions are
preserved (uci-defaults scripts must be `chmod +x`). Only `.gitkeep`
is tracked.

Common contents:

  * **Internal CA(s)** at
    `usr/local/share/ca-certificates/<name>.crt`, with a uci-default
    at `etc/uci-defaults/99-<name>-ca` that appends the cert to
    `/etc/ssl/certs/ca-certificates.crt` on first boot. Sketch:

    ```sh
    #!/bin/sh
    CERT=/usr/local/share/ca-certificates/<name>.crt
    BUNDLE=/etc/ssl/certs/ca-certificates.crt
    MARKER='# <name> internal CA'
    [ -r "$CERT" ] || exit 0
    grep -qF "$MARKER" "$BUNDLE" && exit 0
    { echo; echo "$MARKER"; cat "$CERT"; } >> "$BUNDLE"
    ```
  * **Custom apk feed wiring**: the feed-signing public key at
    `etc/apk/keys/<basename>.pem` (basename must match `--sign-key`
    used by `apk mkndx` on your feed builder), and the feed URL in
    `etc/apk/repositories.d/customfeeds.list`.
  * **Telegraf config** at `etc/telegraf.conf` if you've enabled
    `telegraf-full` via the `private` variant.
  * Anything else infra-specific.

### Baking your own packages

The `public` build pulls extra packages from `x3000/custom-feeds.txt`
(the four vjt forks listed there). For private builds you can layer
your own on top via two gitignored files:

`x3000/custom-feeds.private.local` — same line format as
`custom-feeds.txt` (`<symlink-name> <git-url> <ref> <subdir>`), one
per repo. `prepare.sh private` clones each, refreshes to `<ref>`, and
symlinks the package subdir under `feeds-local/` alongside the public
ones, so they're visible to OpenWrt's feeds machinery as if they'd
always been there. Example:

```
# x3000/custom-feeds.private.local
my-private-pkg  git@github.com:you/my-private-pkg.git  main  openwrt/my-private-pkg
my-other-pkg    git@gitea.example/you/my-other.git    v1.2  openwrt
```

`x3000/config.private.local` — `CONFIG_PACKAGE_<name>=y` lines,
appended to the composed `.config` after `config.private`. Anything
you'd put in `config.private` if it weren't going into the public
repo:

```
# x3000/config.private.local
CONFIG_PACKAGE_my-private-pkg=y
CONFIG_PACKAGE_my-other-pkg=y
```

Both files are absent in a fresh clone — the build silently no-ops
the local-additions step if either doesn't exist.

## On aarch64 build hosts

`x3000/config.common` already disables `CONFIG_GOLANG_BUILD_BOOTSTRAP`
and sets `GOLANG_EXTERNAL_BOOTSTRAP_ROOT="/usr/local/go"`. Install Go
≥ 1.21 there before running `prepare.sh`:

```
wget https://go.dev/dl/go1.23.5.linux-arm64.tar.gz
sudo tar -C /usr/local -xzf go1.23.5.linux-arm64.tar.gz
```

If your Go install lives elsewhere, edit
`CONFIG_GOLANG_EXTERNAL_BOOTSTRAP_ROOT` in `x3000/config.common` before
the `prepare.sh` run that composes it into `.config`.

## Pinning custom packages

`x3000/custom-feeds.txt` defaults to `master` for every custom repo,
which tracks fixes — handy during development but not reproducible.
For production builds, replace each `master` with a commit SHA, e.g.

```
android-tools https://github.com/vjt/openwrt-android-tools.git f24c199 openwrt/android-tools
```

Then `./x3000/prepare.sh` will fetch the repos and check out exactly
those SHAs.

## Installing kernel modules and our packages

Kernel modules only load into the kernel they were built for, and every
`kmod-*` package depends on that exact kernel
(`kernel=<version>~<vermagic>`). Upstream's kmods are built with
upstream's kernel config, not ours, so they never match. Our release
images (from `jeeves-r9` on) therefore point at our own signed apk feed,
<https://vjt.github.io/x3000-feed/>, in
`/etc/apk/repositories.d/x3000feed.list`:

    https://vjt.github.io/x3000-feed/kmods/<tag>/packages.adb
    https://vjt.github.io/x3000-feed/custom/packages.adb

- `kmods/<tag>/` holds every kmod built for that release's kernel.
- `custom/` holds the packages from `x3000/custom-feeds.txt` (adb,
  brotli, qfirehose, quectel-5g-tools, wifi-dethrash-collector,
  luci-app-modemctl), so
  they can be upgraded without reflashing.

On a router running a release image:

    apk update
    apk add kmod-wireguard wireguard-tools

The feed keeps the kmods of the three newest releases. On an older
release `apk update` gets a 404 for the kmods index: upgrade the image
first.

An image you build yourself without `--release` does not point at this
feed, and it is signed with your own build key, so it could not use it
anyway.

## Cutting a release (maintainers)

Releases go through `x3000/release.sh` and nothing else — never a
hand-run `gh release`. It needs, on the host:

  * the feed signing key `private-key.pem` (+ `public-key.pem`) at the
    tree root — every image we ever shipped trusts it; the backup lives
    in the private repo `vjt/x3000-feed-key`;
  * `gh` logged in with push access to `vjt/x3000-feed`;
  * `git`, `jq`, `curl`, `python3`, and a tree that has been built once
    (for `staging_dir/host/bin`).

The build itself goes through `$X3000_BUILD_CMD` (default
`x3000/build.sh`); point it at your build container if you use one.

1. Update and push the tree. The image's version string comes from the
   pushed state (`scripts/getver.sh`), so release.sh refuses an
   unpushed or dirty tree:

       git fetch origin && git rebase origin/openwrt-25.12
       git push --force-with-lease fork openwrt-25.12

2. `x3000/release.sh feed <tag>` — builds public in release mode,
   checks the image itself, stages the feed, resolves
   `kmod-wireguard wireguard-tools` plus every custom package against
   it as the image would (on localhost), publishes it, waits for Pages
   and resolves everything again against the live feed. `--dry-run`
   stops before publishing.
3. Test the image. (For jeeves: `x3000/build.sh private --release <tag>`
   and flash.)
4. `x3000/release.sh upload <tag> --title "<title>" --notes-file <notes.md>`
   — re-checks the artifacts against what `feed` verified, re-runs the
   canary against the live feed, and uploads from `bin-x3000-public/`.
   For an existing tag it replaces the assets instead.

A kernel change (new kernel version or kernel config) needs a new tag:
`feed` refuses to refresh a tag whose kmods were published for another
kernel.

### Shipping a custom package fix without a release

A fix to one of the packages in `x3000/custom-feeds.txt` (e.g.
`quectel-5g-tools`) reaches every image already out there through the
feed's `custom/`, no new tag needed:

1. In the package repo: bump `PKG_VERSION` (published names are
   immutable: the same name with new bytes is kept as published, so the
   fix would never ship), commit, push to the branch
   `custom-feeds.txt` pins (`master`/`main`), CI green.
2. On the build host, from a clean tree pushed to its upstream branch,
   the same environment as `release.sh`:

       X3000_BUILD_CMD="docker exec -u builder -w /home/builder/openwrt <container> x3000/build.sh" \
         FEED_TIMEOUT=3600 x3000/publish-feed.sh custom

   It takes the newest tag in the feed's `TAGS` (its GitHub release must
   exist), builds public in release mode for it (the packages are
   cloned fresh from `custom-feeds.txt`), stages `custom/` over the
   published gh-pages (`kmods/` and `TAGS` untouched), runs the canary
   (the released image against the staged feed) on localhost,
   publishes, waits for Pages and runs the canary again against the
   live feed. `--dry-run` stops before publishing. `FEED_TIMEOUT`: a
   Pages build can sit `queued` for more than the default 10 minutes.
3. On each router: `apk update && apk upgrade <package>`; its
   post-upgrade script restarts the daemons it ships (check them, e.g.
   `logread | grep 5g-watchdog`). A package installed by hand with a
   version (`apk add <package>=<version>`) is pinned in
   `/etc/apk/world`, and `apk upgrade` silently keeps the old one:
   `apk add <package>=<new version>`, then `apk add <package>` to drop
   the pin. Not `apk add -u`: it upgrades the dependencies too.

If `feed` fails after it published (step 6/7: the Pages wait or the live
canary), re-run `x3000/release.sh feed <tag>`: it takes the refresh path
(same kernel, immutable names) and only re-packs. `publish-feed.sh`
rebuilds public too, so a `feed` whose `upload` is still pending must be
re-run before uploading.

The canary retries an index that does not load (`apk add --initdb`
exits 0 without it, and `--simulate` would then report "no such
package"): three attempts, 10 s apart, then it fails naming the index.
An UNTRUSTED index fails at once.

The tooling has hermetic tests: `x3000/tests/run.sh`.

## Layout

```
x3000/
├── README.md           This file.
├── prepare.sh          Variant-aware tree setup: feeds-local/, feeds.conf,
                        composes .config and files/ from common + variant
                        sources, applies x3000/patches/ with `-F 0`.
├── build.sh            One-shot driver: prepare.sh + make with a
                        variant-specific BIN_DIR (bin-x3000-<variant>/);
                        --release <tag> for release builds.
├── release.sh          The only way to cut a release: publishes and
                        verifies the apk feed, then uploads the image
                        (see "Cutting a release").
├── publish-feed.sh     Refreshes custom/ on the apk feed without a
                        release.
├── lib/feed.sh         Every feed check, shared by the scripts above
                        and prepare.sh.
├── tests/              Hermetic tests for all of it (tests/run.sh).
├── feeds.conf          Verbatim copy installed at /feeds.conf
                        (with feeds-local/ rewritten to absolute path).
├── custom-feeds.txt    Tracked repo list driving prepare.sh.
├── custom-feeds.private.local   *(optional, gitignored)* extra repos for
                        your private build. Same line format as
                        custom-feeds.txt.
├── config.common       Shared build-config overlay (target + the bulk of
                        package selections).
├── config.private      Private-only delta (telegraf-full, etc.).
├── config.public       Public-only delta (explicit unsets for telegraf).
├── config.private.local *(optional, gitignored)* extra CONFIG_PACKAGE_…
                        lines for your private build. Appended to .config
                        after config.private.
├── files-common/       Rootfs overlay shipped in every variant:
                        sysupgrade.conf, and the uci-defaults that
                        creates the `wwan` uplink.
├── files-private/      Rootfs overlay only in private. Per-builder slot:
                        only .gitkeep is tracked, all contents are
                        gitignored, so each builder keeps their internal
                        CA / feed-signing pubkey / customfeeds.list
                        local. Empty in a fresh clone — populate before
                        building private if you need any of those.
├── files-public/       Rootfs overlay only in public (currently empty).
└── patches/            Unified diffs applied to feeds/ files after
                        `feeds install -a`. patch is invoked with
                        --forward and -F 0 so the loop is idempotent
                        AND a context drift is a hard fail. Currently:
                          * 0001-modemmanager-tty-honour-ignore-tty.patch
                          * 0002-curl-disable-brotli-autodetect.patch
target/linux/generic/pending-6.12/
└── gl-x3000-quectel-pci-id.patch   Kernel patch.
target/linux/mediatek/dts/
└── mt7981a-glinet-gl-x3000-xe3000-common.dtsi   pcie_port_pm=off
target/linux/mediatek/filogic/base-files/etc/hotplug.d/wwan/
└── 10-mhi-runtime-pm               Pins the modem endpoint's
                                    power/control to `on`.
```

`prepare.sh` writes its composed outputs to `/.config` and `/files/`
(both gitignored), and records the active variant in `/.x3000-variant`.

## Post-flash modem config

On first boot the image creates the cellular uplink
(`x3000/files-common/etc/uci-defaults/90-x3000-wwan`):

```
network.wwan=interface
network.wwan.proto='modemmanager'
network.wwan.device='/sys/devices/platform/soc/11280000.pcie/pci0000:00/0000:00:00.0/0000:01:00.0'
network.wwan.iptype='ipv4v6'
```

and adds `wwan` to the `wan` firewall zone. There is no APN: MM
connects with an empty one and the network assigns its default. If
your carrier wants a specific APN:

```sh
uci set network.wwan.apn='<your-apn>'
uci commit network
ifup wwan
```

The script runs again after every sysupgrade but never overrides
existing config: a `network.wwan` that already exists (from an older
image, or a WiFi client uplink under the same name) is left alone,
and so is a `wwan` already listed in any firewall zone. An unzoned
`wwan` does get added to `wan`. To reset an old `wwan` to the image
default, `uci delete network.wwan; uci commit network` and run
`sh /rom/etc/uci-defaults/90-x3000-wwan`.

The `device` field must point at the modem's PHYSICAL parent
(the PCI device for MHI), not its wwan child.
