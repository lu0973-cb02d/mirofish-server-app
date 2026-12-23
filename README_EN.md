# MiroFish Server + Mobile App

A personal derivative of [MiroFish](https://github.com/666ghj/MiroFish). It runs the simulation engine on your own Linux server. You use it from an Android app or from a browser, including on an iPhone.

This is not an official MiroFish release.

## What it does

**Simulations**

- Upload material, build the graph, prepare the characters, simulate, read the report and talk to the characters.
- The preparation starts when the graph is built, and the report when the simulation is done. You are asked once, before the simulation starts.
- See roughly how many model calls a run will take. Run one platform only, fewer rounds, or set a limit on calls.
- Run again with other settings. The last run is archived, its report is marked outdated and the characters are reused.
- After an interruption, a retry continues the graph, the preparation and the report from what is already done. A simulation cannot continue from the round it stopped in, but its records can still be used for a report.

**Reports and projects**

- Copy, share or download reports. Conversations are kept on the server and show on every device.
- Search, rename and delete projects. Deleting also removes the graph at Zep, the simulations and the reports.
- The Android app can notify you when a run ends, a report is ready or something fails.

**Models and security**

- Several model sources with ordered fallback, set per kind of work. Vertex Gemini key rotation and several Zep accounts.
- Password login with lockout, encrypted key storage and redacted logs.

## Install

You need an Ubuntu 22.04 or 24.04 x64 server with root access, a domain that points to it, ports 80 and 8443, a model provider and a Zep account.

~~~bash
# On the server: get a certificate
apt-get install -y certbot
certbot certonly --standalone -d <your-domain>

# On your computer: pack the code and copy it
git archive --format=tar.gz -o mirofish.tgz HEAD
scp mirofish.tgz root@<server>:/root/

# On the server: install, then set the password
mkdir -p /root/mf-src && tar -xzf /root/mirofish.tgz -C /root/mf-src
bash /root/mf-src/deploy/server/install.sh /root/mirofish.tgz <your-domain>
sudo -u mirofish env MIROFISH_DATA_ROOT=/var/lib/mirofish/data \
  /opt/mirofish/app/backend/.venv/bin/python -m local_studio.remote_auth set-password
~~~

Open `https://<your-domain>:8443` in a browser, or enter `<your-domain>:8443` in the app. The browser can show a QR code with the address for the app; the password is entered separately.

To update, run the same steps with the new code. The installer asks before it interrupts running work (`--force` skips the question), goes back to the previous version when the new one does not start, and keeps your settings, data and password.

The [Chinese guide](README.md) has the full reference: settings, going back to an older version, changing the domain, backups and uninstalling. To run one isolated instance per person with Docker, see [workspaces](deploy/workspace/README.md) (in Chinese).

## Android app

You need Node.js 22, JDK 17 and the Android SDK (compileSdk 35).

~~~bash
cd mobile
npm ci
npm run build
npx cap sync android
cd android && ./gradlew assembleDebug
~~~

Use the same version of the app and the server.

## Development

~~~bash
uv sync --project backend --frozen
uv run --project backend --frozen python -m pytest -q
npm ci --prefix mobile
npm --prefix mobile test
~~~

The backend tests run the whole flow against a fake model and a fake Zep. They cost nothing.

## Security

Never commit API keys, passwords, certificates, server addresses, uploaded material or generated reports. See [CONTRIBUTING.md](CONTRIBUTING.md) before you open an issue.

## License

AGPL-3.0. Upstream attribution and source information are in [NOTICE.md](NOTICE.md).
