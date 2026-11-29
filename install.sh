#!/usr/bin/env bash
# One-time setup for the SPARTACUS screen.
#   install.sh               install the udev rule (sudo, only if it changed) and check access
#   install.sh --link        also link this copy into ~/.local/bin
#   install.sh --service     also enable a user service that shows the dashboard at login
#   install.sh --launcher    also put the window into the GNOME app grid
#   install.sh --cooling     also let that service drive the cooler's hub from now on (pump and
#                            fan duties). The old cooling monitor is switched off for good:
#                            only one program may write to the hub. It stays installed, so
#                            "systemctl --user enable --now cooling-monitor" brings it back.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
rule=/etc/udev/rules.d/51-deepcool.rules
app_id=io.github.spartacus_screen.SpartacusScreen
do_link=0
do_service=0
do_launcher=0
do_cooling=0
for arg in "$@"; do
    case "$arg" in
        --link) do_link=1 ;;
        --service) do_service=1 ;;
        --launcher) do_launcher=1 ;;
        --cooling) do_cooling=1 ;;
        *) echo "usage: $0 [--link] [--service] [--launcher] [--cooling]" >&2; exit 2 ;;
    esac
done

if [ "$(id -u)" -ne 0 ] && ! cmp -s "$here/udev/51-deepcool.rules" "$rule"; then
    echo "Installing the udev rule (asks for your password)..."
    sudo install -m 644 -o root -g root "$here/udev/51-deepcool.rules" "$rule"
    sudo udevadm control --reload-rules
    # apply the new rule to devices that are already plugged in
    sudo udevadm trigger --subsystem-match=usb --property-match=ID_VENDOR_ID=3633 --action=add
    sudo udevadm trigger --subsystem-match=hidraw --property-match=ID_VENDOR_ID=3633 --action=add
fi

"$here/spartacus" devices

if [ "$do_link" = 1 ]; then
    mkdir -p "$HOME/.local/bin"
    ln -sfn "$here/spartacus" "$HOME/.local/bin/spartacus"
    echo "Linked $HOME/.local/bin/spartacus"
fi
if [ "$do_service" = 1 ]; then
    unit="$HOME/.config/systemd/user/spartacus-dashboard.service"
    mkdir -p "$(dirname "$unit")"
    sed "s|@DIR@|$here|" "$here/packaging/spartacus-dashboard.service.in" > "$unit"
    systemctl --user daemon-reload
    systemctl --user restart spartacus-dashboard.service
    systemctl --user enable spartacus-dashboard.service
    echo "Screen service enabled: systemctl --user status spartacus-dashboard"
fi
if [ "$do_launcher" = 1 ]; then
    entry="$HOME/.local/share/applications/$app_id.desktop"
    mkdir -p "$(dirname "$entry")"
    sed -e "s|@EXEC@|$here/spartacus|" -e "s|@ICON@|$here/packaging/spartacus-screen.png|" \
        -e "s|@APP_ID@|$app_id|" "$here/packaging/spartacus-screen.desktop.in" > "$entry"
    echo "App grid entry: $entry"
fi
if [ "$do_cooling" = 1 ]; then
    # the daemon does the switching itself, in the right order: the old monitor off first,
    # then it takes the hub; see "spartacus cooling"
    if ! systemctl --user is-active --quiet spartacus-dashboard.service; then
        echo "The screen service is not running: run '$0 --service' first." >&2
        exit 1
    fi
    "$here/spartacus" cooling --enable
    echo "Cooling is driven by the screen service now. To go back to the old monitor:"
    echo "  systemctl --user enable --now cooling-monitor.service && $here/spartacus cooling --disable"
fi
