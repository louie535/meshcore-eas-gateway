# MeshCore EAS Gateway v2.2

Standalone NWS weather-alert relay, WeatherAPI observations and monthly gateway
test messages over a MeshCore companion radio. No SMTP or Pushover dependency.
Not an official EAS receiver or a substitute for official warnings.

## Install on Debian or Raspberry Pi OS

```bash
sudo apt update
sudo apt install python3 python3-requests pipx
pipx install meshcore-cli
sudo usermod -aG dialout "$USER"
ls -l /dev/serial/by-id/
cp config_local.example.py config_local.py
chmod 600 config_local.py
nano config_local.py
```

Log out/in for the serial group change. Set MESHCORE_PORT and MESHCORE_CLI
to your port and meshcli executable. Set CHANNEL_NAME to the selected radio
channel, CHANNEL to its index, NWS_STATES, AREAS, SAME_STATE_CODES, TIMEZONE,
NWS_USER_AGENT, WEATHER_API_KEY and LOCATION. Configure the radio channel/key
on the radio itself. The example has blank settings; it is not a real deployment.

## Verify before going live

```bash
python3 meshcore_gateway_v2.py --preview
python3 meshcore_gateway_v2.py --check-radio
```

Preview fetches alerts but does not transmit. Check-radio verifies the channel;
stop any other process using that radio first. The following sends live:

```bash
python3 meshcore_gateway_v2.py --weather
python3 meshcore_gateway_v2.py --alerts
python3 meshcore_gateway_v2.py
```

## Optional systemd service

Create /etc/systemd/system/meshcore_eas.service (replace USER and PATH with your
service account and absolute checkout path).

```ini
[Unit]
Description=MeshCore EAS Gateway
Wants=network-online.target
After=network-online.target

[Service]
User=USER
WorkingDirectory=/PATH
ExecStart=/usr/bin/python3 /PATH/meshcore_gateway_v2.py
Restart=on-failure
RestartSec=15
UMask=0077

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now meshcore_eas
sudo journalctl -u meshcore_eas -f
```

The gateway persists alert IDs, packet progress, weather slots and monthly test
state locally. Preserve those files during upgrades. Do not run alongside v3
on the same radio. A successful command is not confirmation of RF reception.
