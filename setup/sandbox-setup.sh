#!/bin/bash
# Run as root inside the sandbox's WSL distro (through stdin), by setup/make_sandbox.py. Safe to run again.
#
# Turns a stock Ubuntu 24.04 into what the app's "Sandbox computer" choice needs: a browser, a few everyday tools, and
# the user a model runs as (agent) with no way to become root. Root here could mount the Windows drives by hand, so
# everything rests on that last point.
set -uo pipefail
export DEBIAN_FRONTEND=noninteractive

echo "== waiting for the system to finish starting =="
for _ in $(seq 1 60); do
  state="$(systemctl is-system-running 2>/dev/null || true)"
  case "$state" in running|degraded) break;; esac
  sleep 2
done
echo "system: ${state:-unknown}"
cloud-init status --wait >/dev/null 2>&1 || true

echo "== everyday tools from Ubuntu's archive =="
apt-get update -q 2>&1 | tail -1
apt-get install -y -q --no-install-recommends ca-certificates curl wget unzip xz-utils file python3 python3-pip python3-venv snapd 2>&1 | tail -2

echo "== the browser (Chromium, from Ubuntu's snap store) =="
snap wait system seed.loaded 2>/dev/null || true
if ! snap list chromium >/dev/null 2>&1; then
  for try in 1 2 3; do
    snap install chromium 2>&1 | tail -1 && break
    sleep 10
  done
fi
snap list chromium 2>/dev/null | tail -1

echo "== the model's user: an ordinary one, with no way to root =="
# any other ordinary user the image came with is not needed here, and leaves user number 1000 free for the model's user
for other in $(awk -F: '$3 >= 1000 && $3 < 60000 && $1 != "agent" {print $1}' /etc/passwd); do
  pkill -KILL -u "$other" >/dev/null 2>&1 || true
  userdel -r "$other" >/dev/null 2>&1 || true
done
id agent >/dev/null 2>&1 || useradd --create-home --shell /bin/bash --uid 1000 agent 2>/dev/null || useradd --create-home --shell /bin/bash agent
for group in sudo docker adm lxd disk; do gpasswd -d agent "$group" >/dev/null 2>&1 || true; done
rm -f /etc/sudoers.d/*agent* 2>/dev/null || true
passwd -l root >/dev/null 2>&1 || true
passwd -l agent >/dev/null 2>&1 || true
# su needs a password that nobody has; pkexec is how a desktop would ask for one
chmod 0750 /usr/bin/pkexec 2>/dev/null || true

echo "== things that listen or reach out for no reason here =="
for unit in ssh.service sshd.service ssh.socket cups.service cups.socket cups.path cups-browsed.service snap.cups.cupsd.service snap.cups.cups-browsed.service avahi-daemon.service avahi-daemon.socket bluetooth.service ModemManager.service \
            wpa_supplicant.service landscape-client.service wsl-pro.service apport.service unattended-upgrades.service \
            cloud-init.service cloud-init-local.service cloud-config.service cloud-final.service; do
  systemctl disable --now "$unit" >/dev/null 2>&1 || true
done
snap stop --disable cups >/dev/null 2>&1 || true      # the printing service comes along with the browser; nothing here prints
systemctl disable --now udisks2.service >/dev/null 2>&1 || true
systemctl mask udisks2.service >/dev/null 2>&1 || true
touch /etc/cloud/cloud-init.disabled 2>/dev/null || true
systemctl daemon-reload

echo "== Windows stays out =="
cat > /etc/wsl.conf <<'CONF'
# Written by the Local Models app (setup/sandbox-setup.sh). Do not loosen: these lines are the wall.
[boot]
systemd=true

[user]
default=agent

[automount]
enabled=false
mountFsTab=false

[interop]
enabled=false
appendWindowsPath=false
CONF

echo "== a clean home =="
install -d -o agent -g agent /home/agent/downloads /home/agent/work
echo "lm-sandbox 1 $(date -Iseconds)" > /etc/lm-sandbox
loginctl enable-linger agent >/dev/null 2>&1 || true      # the user's session directory exists without a login

echo "== result =="
echo "agent: user number $(id -u agent), groups: $(id -nG agent)"
echo "agent sudo -n: $(su -s /bin/bash agent -c 'sudo -n true 2>&1 | head -1' || true)"
echo "root password: $(passwd -S root | awk '{print $2}') (L = locked)"
echo "listening: $(ss -ltnH 2>/dev/null | awk '{print $4}' | tr '\n' ' ')"
echo "chromium: $(su -l agent -c 'chromium --version 2>/dev/null | head -1')"
su -l agent -c 'command -v chromium >/dev/null' && echo "SETUP-OK" || echo "SETUP-FAILED: chromium is not installed for the model's user"
