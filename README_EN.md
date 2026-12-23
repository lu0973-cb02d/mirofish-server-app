# MiroFish Server + Mobile App

A personal derivative of [MiroFish](https://github.com/666ghj/MiroFish). It runs the simulation engine on your own Linux server. You use it from an Android app or from a browser, including on an iPhone.

This is not an official MiroFish release.

## What it does

**Simulations**

- Upload material, build the graph, prepare the characters, simulate, read the report and talk to the characters.
- The preparation starts when the graph is built, and the report when the simulation is done. You are asked once, before the simulation starts.
- See roughly how many model calls a run will take. Run one platform only, fewer rounds, or set a limit on calls.
- Try an idea on a small scale in [MiroFish Pocket](https://github.com/lu0973-cb02d/mirofish-pocket), export its setup, and choose the file on the page for a new simulation. The name, the material and the question are filled in. The characters and events of Pocket are added to the material as text, for the full version to work out its own characters from; choose the rounds and platforms again.
- Run again with other settings. The last run is archived, its report is marked outdated and the characters are reused.
- After an interruption, a retry continues the graph, the preparation and the report from what is already done. A simulation cannot continue from the round it stopped in, but its records can still be used for a report.

**Reports and projects**

- Copy, share or download reports. Conversations are kept on the server and show on every device.
- Search, rename and delete projects. Deleting also removes the graph at Zep, the simulations and the reports.
- The Android app can notify you when a run ends, a report is ready or something fails.

**Models and security**

- Several model sources with ordered fallback, set per kind of work. Vertex Gemini key rotation and several Zep accounts.
- Password login with lockout, encrypted key storage and redacted logs.

## Install the server

You need an Ubuntu 22.04 or 24.04 x64 server with root access, a domain that points to it (without one, use `<IP with dashes>.sslip.io`), open ports 80 and 8443, a model provider and a Zep account.

The Python packages and the recommendation model take about 2.5 GB of disk. A simulation that runs or waits for interviews takes about 1.3 GB of memory (measured with 12 characters).

Log in to the server and run:

~~~bash
curl -fsSL https://raw.githubusercontent.com/lu0973-cb02d/mirofish-server-app/main/deploy/server/get.sh | sudo bash -s -- <your-domain>
~~~

It gets an HTTPS certificate (the first time it asks for an email address and whether you accept the terms), downloads the code, installs nginx, uv and Python, builds the web page, downloads the recommendation model of about 1.1 GB, creates the user `mirofish` and the system service, and lets you set the password. The installer and the `mirofish` command speak Chinese only.

Then open `https://<your-domain>:8443` in a browser, or enter the same address in the app. The browser can show a QR code with the address for the app; the password is entered separately.

- If a web site already uses port 80, get the certificate yourself first: `apt-get install -y python3-certbot-nginx`, then `certbot certonly --nginx -d <your-domain>`.
- If the server cannot reach Hugging Face, add `--skip-model` to the command, or put `HF_ENDPOINT=<mirror>` into `/etc/mirofish/studio.env` and run it again. Without the model, simulations still work, but the feed platform recommends posts at random.
- To install code you changed yourself, run `git archive --format=tar.gz -o mirofish.tgz HEAD`, copy `mirofish.tgz` and `deploy/server/install.sh` to the server and run `bash install.sh mirofish.tgz <your-domain>` there.

## Look after the server

The server has a `mirofish` command now. `mirofish help` lists everything it can do.

**Update**: `mirofish update`. Projects, keys and the password are kept. It asks before it interrupts running work (`--force` skips the question) and goes back to the previous version when the new one does not start. Versions up to 2.0 do not have the command yet; run the install command again there.

**Settings** go into `/etc/mirofish/studio.env`, one per line. Run `systemctl restart mirofish-studio` afterwards; this interrupts running work.

| Setting | What it does | Default |
| --- | --- | --- |
| `HF_ENDPOINT` | Mirror for the recommendation model | Hugging Face |
| `MIROFISH_RECSYS_DOWNLOAD_MINUTES` | How long a run waits for that model when it is not downloaded yet | 15 |
| `MIROFISH_INTERVIEW_IDLE_MINUTES` | Minutes without an interview after which a finished simulation is closed to free its memory. `0` keeps it open | 180 |
| `MIROFISH_AUTOBACKUP_MAX_MB` | How much space automatic backups may take. At least 3 are kept | 2048 |
| `MF_PRICES` | Prices for the cost estimate on the settings page, see [workspaces](deploy/workspace/README.md) (in Chinese) | no estimate |

The CPU build of torch is installed by default. For an NVIDIA card run `MIROFISH_TORCH_INDEX=https://download.pytorch.org/whl/cu128 mirofish update`. The choice is remembered; `none` goes back to the CPU build.

**Go back to an older version**: the last two are in `/opt/mirofish/app.prev.<time>`. Your data does not go back with them.

~~~bash
systemctl stop mirofish-studio
mv /opt/mirofish/app /opt/mirofish/app.new-version
mv /opt/mirofish/app.prev.<time> /opt/mirofish/app
cp /opt/mirofish/app/deploy/server/mirofish-studio.service /etc/systemd/system/
systemctl daemon-reload && systemctl start mirofish-studio
~~~

**Change the domain**: point the new domain to the server and run the install command with it.

**Back up**: `mirofish backup mirofish-backup.tgz` saves the projects, reports, API keys, password and settings, but not the graphs at Zep. The file also holds the key that unlocks the API keys, so keep it on another machine and do not share it. On a new server, add `--restore <file>` to the install command. This only works on a server that has no data yet. The automatic backups in `/var/lib/mirofish/data/record_backups` hold no API keys and are on the same disk, so they do not replace this one.

**Uninstall**:

~~~bash
systemctl disable --now mirofish-studio
rm /etc/systemd/system/mirofish-studio.service && systemctl daemon-reload
rm /etc/nginx/sites-enabled/mirofish /etc/nginx/sites-available/mirofish /etc/nginx/mirofish-proxy.conf
systemctl reload nginx
rm /etc/letsencrypt/renewal-hooks/deploy/mirofish-nginx-reload.sh
rm -rf /opt/mirofish /etc/mirofish /usr/local/bin/mirofish
~~~

Your projects, reports, backups and keys stay in `/var/lib/mirofish`. Delete that folder and run `userdel mirofish` only when you are sure.

To run one isolated instance per person with Docker, see [workspaces](deploy/workspace/README.md) (in Chinese).

## Android app

Use the same version of the app and the server. The app is in Chinese only.

You need Node.js 22, JDK 17 and the Android SDK (compileSdk 35).

~~~bash
cd mobile
npm ci
npm run build
npx cap sync android
cd android && ./gradlew assembleDebug
~~~

For a release build, put `storeFile`, `storePassword`, `keyAlias` and `keyPassword` into `~/.mirofish-android/keystore.properties` and run `./gradlew assembleRelease`.

## Windows desktop app

The desktop app runs the whole engine on your computer, without a server. The installers are on the [releases page](https://github.com/lu0973-cb02d/mirofish-server-app/releases); take `MiroFish-Studio-Full-<version>-Setup.exe` when you start from scratch. Switch between Chinese and English at the top right. The [Windows guide](docs/WINDOWS_DESKTOP.md) is in Chinese.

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
