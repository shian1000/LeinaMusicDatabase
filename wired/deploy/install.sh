#!/bin/bash
# Sets up MusicDatabaseWired on a rented Debian 13 server that does nothing else. Run it there as
# root from the unpacked bundle (make_bundle.sh); run again to update. Every step says what it
# changes and asks first. "Installing on a rented server" in wired/README.md goes through it.
set -euo pipefail
umask 022

SOURCE=$(cd "$(dirname "$0")/../.." && pwd)
CODE=/opt/musicdatabase-wired
DATA=/var/lib/musicdatabase-wired
KEYS=/etc/ssh/musicdatabase-wired-keys
SSHD=/etc/ssh/sshd_config.d/10-musicdatabase-wired.conf

ask() {
    local answer
    read -r -p "$1 [y/N] " answer </dev/tty
    [[ $answer == [yY]* ]]
}
step() { printf '\n== %s\n' "$1"; }
stop() { echo "$1" >&2; exit 1; }

[[ $EUID -eq 0 ]] || stop "Run it as root."
. /etc/os-release
[[ $ID == debian && $VERSION_ID == 13 ]] || ask "This is $PRETTY_NAME, not Debian 13, the only one planned for. Go on?" || exit 1

step "Packages"
echo "Installs python3-venv, openssl, nftables, openssh-server and unattended-upgrades from Debian."
if ask "Install them?"; then
    apt-get update -q
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3-venv openssl nftables openssh-server unattended-upgrades
fi
python3 -c 'import sys; sys.exit(sys.version_info[:2] != (3, 13))' || stop "MusicDatabaseWired needs Python 3.13."

step "The program"
echo "Makes the account 'mdw' (no password, no admin rights), puts the code into $CODE, which only"
echo "root can change, and its Python packages from PyPI next to it. Data stays in $DATA."
ask "Go on?" || exit 1
id mdw &>/dev/null || useradd --system --home-dir "$DATA" --no-create-home --shell /bin/sh mdw
usermod -p '*' mdw  # no password fits, and unlike a locked account its ssh key works
install -d -o mdw -g mdw -m 700 "$DATA"
new=$CODE.new
rm -rf "$new"
install -d -m 755 "$new"
cp -r "$SOURCE/wired" "$SOURCE/src" "$SOURCE/migrations" "$new/"
rm -rf "$new/wired/venv" "$new/wired/data" "$new/wired/.env"
if [[ -f $CODE/wired/.env ]]; then
    cp "$CODE/wired/.env" "$new/wired/.env"
else
    echo "Addresses this server has: $(hostname -I)"
    read -r -p "Listen on which of them (separated by spaces): " addresses </dev/tty
    read -r -p "Port for the phones: " port </dev/tty
    [[ $port =~ ^[0-9]+$ && -n $addresses ]] || stop "An address and a port are needed."
    printf 'WIRED_ADDRESSES=%s\nWIRED_PORT=%s\nWIRED_DATA_DIR=%s\n' "$addresses" "$port" "$DATA" >"$new/wired/.env"
fi
chown -R root:root "$new"
chmod -R u=rwX,go=rX "$new"
# Made where it will be used: a venv can't be moved
systemctl stop musicdatabase-wired 2>/dev/null || true
rm -rf "$CODE.old"
[[ -d $CODE ]] && mv "$CODE" "$CODE.old"
mv "$new" "$CODE"
if ! { python3 -m venv "$CODE/wired/venv" \
        && "$CODE/wired/venv/bin/pip" install -q --no-deps --only-binary :all: -r "$CODE/wired/requirements.txt"; }; then
    rm -rf "$CODE"
    [[ -d $CODE.old ]] && mv "$CODE.old" "$CODE" && systemctl start musicdatabase-wired
    stop "The packages couldn't be installed; the version from before is back, if there was one."
fi
python3 -m compileall -q "$CODE/wired" "$CODE/src" || true
port=$(sed -n 's/^WIRED_PORT=//p' "$CODE/wired/.env")
cat >/usr/local/sbin/mdw-menu <<MENU
#!/bin/sh
# MusicDatabaseWired's users and requests
exec runuser -u mdw -- $CODE/wired/venv/bin/python $CODE/wired/mdw.py menu
MENU
chmod 755 /usr/local/sbin/mdw-menu

step "The service"
echo "Starts MusicDatabaseWired now, at every boot and again after a failure; its log takes at most 100 MB."
if ask "Go on?"; then
    install -m 644 "$CODE/wired/deploy/musicdatabase-wired.service" /etc/systemd/system/
    install -d /etc/systemd/journald.conf.d
    printf '[Journal]\nSystemMaxUse=100M\n' >/etc/systemd/journald.conf.d/musicdatabase-wired.conf
    systemctl daemon-reload
    systemctl restart systemd-journald
    systemctl enable musicdatabase-wired
    systemctl restart musicdatabase-wired
    sleep 5
    systemctl is-active --quiet musicdatabase-wired || { journalctl -u musicdatabase-wired -n 20 --no-pager; stop "It didn't start."; }
    journalctl -u musicdatabase-wired -n 5 --no-pager -o cat
fi

step "SSH"
echo "Logging in with a password is switched off, for everyone. The home server's key gets the account"
echo "'mdw' and can only fetch requests; the account itself can't change that."
admin_keys=$(cat /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys 2>/dev/null | grep -c '^[^#]' || true)
if [[ $admin_keys -eq 0 ]]; then
    echo "SKIPPED: there's no key of yours on this server yet, so you would lock yourself out."
    echo "Add it (ssh-copy-id from your computer), log in with it once, then run this again."
elif ask "You have logged in with your own key, not a password, and want this?"; then
    if [[ ! -s $KEYS ]]; then
        echo "MusicDatabase at home shows the key: Settings -> Server -> Leina server -> Show this computer's key."
        read -r -p "Paste it here (empty = later, into $KEYS): " key </dev/tty
        printf '%s\n' "$key" >"$KEYS"
        [[ -z $key ]] || ssh-keygen -l -f "$KEYS" >/dev/null || { rm -f "$KEYS"; stop "That isn't a public key."; }
    fi
    chown root:root "$KEYS"
    chmod 644 "$KEYS"
    cat >"$SSHD" <<SSHD
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password

Match User mdw
    AuthorizedKeysFile $KEYS
    ForceCommand $CODE/wired/venv/bin/python $CODE/wired/mdw.py handover
    DisableForwarding yes
    PermitTTY no
    PermitUserRC no
SSHD
    if sshd -t && sshd -T | grep -x 'passwordauthentication no' >/dev/null; then
        systemctl reload ssh
        echo "Done. Keep this window open and check in another one that you can still log in."
    else
        rm -f "$SSHD"
        stop "sshd doesn't take these settings (is PasswordAuthentication set elsewhere?); nothing changed."
    fi
    echo "This server's key, to compare in MusicDatabase (Accept the server's key):"
    ssh-keygen -l -f /etc/ssh/ssh_host_ed25519_key.pub
fi

step "Firewall"
ssh_ports=$(sshd -T | sed -n 's/^port //p' | paste -sd, -)
echo "Everything from outside is closed, over IPv4 and IPv6, except SSH ($ssh_ports), port $port and ping."
echo "It replaces /etc/nftables.conf (the old one is kept as nftables.conf.before-mdw)."
if ask "Switch it on?"; then
    [[ -e /etc/nftables.conf.before-mdw || ! -e /etc/nftables.conf ]] || cp -p /etc/nftables.conf /etc/nftables.conf.before-mdw
    sed -e "s/@SSH_PORTS@/$ssh_ports/" -e "s/@PORT@/$port/" "$CODE/wired/deploy/nftables.conf" >/etc/nftables.conf.new
    nft -c -f /etc/nftables.conf.new || stop "This server doesn't take the firewall's rules; nothing changed."
    # Locked out? It opens again by itself
    systemd-run --quiet --collect --unit=mdw-firewall-undo --on-active=90 /usr/sbin/nft delete table inet mdw
    nft -f /etc/nftables.conf.new
    echo "On. Now log in from another window within 90 seconds; without an answer it's switched off again."
    if ask "Could you log in?"; then
        systemctl stop mdw-firewall-undo.timer
        mv /etc/nftables.conf.new /etc/nftables.conf
        systemctl enable nftables
        nft -f /etc/nftables.conf
    else
        systemctl stop mdw-firewall-undo.timer 2>/dev/null || true
        nft delete table inet mdw 2>/dev/null || true
        rm -f /etc/nftables.conf.new
        echo "Switched off."
    fi
fi

step "Security updates"
echo "Debian's security updates install by themselves every day, with a restart at 4:30 when one needs it."
if ask "Switch it on?"; then
    printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' >/etc/apt/apt.conf.d/20auto-upgrades
    printf 'Unattended-Upgrade::Automatic-Reboot "true";\nUnattended-Upgrade::Automatic-Reboot-Time "04:30";\n' \
        >/etc/apt/apt.conf.d/52musicdatabase-wired
fi

rm -rf "$CODE.old"
printf '\nDone. Make the users with: mdw-menu\n'
