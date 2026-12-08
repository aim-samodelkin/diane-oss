#!/usr/bin/env bash
# Настройка хоста Дайаны. Идемпотентный: можно запускать повторно.
# Запуск: scp deploy/server/bootstrap.sh root@<ip>:/root/ && ssh root@<ip> bash /root/bootstrap.sh
# Ключ для пользователя diane берётся из /root/.ssh/authorized_keys.
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive

echo "== пакеты"
apt-get update -q
apt-get install -y -q ufw fail2ban unattended-upgrades git age curl

echo "== docker"
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sh
fi

echo "== пользователь diane"
if ! id diane >/dev/null 2>&1; then
  useradd --create-home --shell /bin/bash diane
fi
usermod -aG docker diane
install -d -m 700 -o diane -g diane /home/diane/.ssh
install -m 600 -o diane -g diane /root/.ssh/authorized_keys /home/diane/.ssh/authorized_keys

echo "== каталоги"
install -d -m 755 -o diane -g diane /opt/diane
install -d -m 700 -o diane -g diane /opt/diane-secrets

echo "== ssh: только ключи"
cat > /etc/ssh/sshd_config.d/10-diane.conf <<'CONF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
CONF
sshd -t
systemctl reload ssh

echo "== ufw: 22, 80, 443"
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable

echo "== fail2ban"
cat > /etc/fail2ban/jail.d/sshd.local <<'CONF'
[sshd]
enabled = true
maxretry = 5
bantime = 1h
CONF
systemctl enable --now fail2ban
systemctl restart fail2ban

echo "== автообновления безопасности"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'CONF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
CONF
systemctl enable --now unattended-upgrades

echo "== готово"
