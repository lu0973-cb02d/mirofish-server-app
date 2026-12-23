# MiroFish 服务器 + 手机 App

[English overview](README_EN.md) · [独立工作区部署](deploy/workspace/README.md) · [已发布版本](https://github.com/lu0973-cb02d/mirofish-server-app/releases)

把 [MiroFish](https://github.com/666ghj/MiroFish)（群体智能推演引擎）部署到自己的 Linux 服务器上，用安卓手机或浏览器远程完成整套推演：

上传资料 → 生成本体 → 构建图谱 → 准备推演环境 → 多智能体推演 → 生成分析报告 → 和报告助手对话、采访推演里的角色。

手机 App 和服务器请用同一个版本。版本对不上时 App 会提示，旧服务端缺少的功能会自动隐藏。

> 本项目是基于上游 MiroFish 的个人衍生版，不是官方发行版。早期的 Windows 桌面版说明见 [docs/WINDOWS_DESKTOP.md](./docs/WINDOWS_DESKTOP.md)。

## 架构

```
安卓 App / 浏览器 ──HTTPS:8443──▶ nginx ──▶ 工作台 local_studio (127.0.0.1:3888)
                                     │  登录校验、模型/Zep 配置、密钥加密保存、自动备份
                                     │  模型路由：按顺序兜底，按工作分别选模型
                                     ▼
                                   推演引擎 backend (127.0.0.1:5001)
                                     │  本体、图谱、人设、OASIS 推演、报告、采访
                                     ▼
                         模型来源（OpenAI 兼容接口 / Vertex Gemini）、Zep Cloud
```

- 服务器只对外开放 8443 端口，工作台和推演引擎都只监听本机。
- 服务以独立的低权限用户 `mirofish` 运行，程序目录只读，数据放在 `/var/lib/mirofish`。

## 主要功能

**推演**

- 手机或浏览器完成全流程。iPhone 和电脑直接打开 `https://<你的域名>:8443`。
- 图谱建好后自动准备推演环境，跑完后自动写报告。中间只停一次，等你确认开跑。
- 开跑前显示大约要调用多少次模型。可以只跑一个平台、少跑几轮，或限制最多调用次数。
- 跑完可以换设置重新推演。上一次的记录会存档，旧报告会标为过期，角色人设不用重做。
- 可以先在手机上用 [MiroFish Pocket](https://github.com/lu0973-cb02d/mirofish-pocket) 小规模试，再导出设定，在新建页选中那个文件，名称、资料和问题会自动填好。Pocket 里的角色和事件写在资料后面，供完整版重新整理角色时参考；轮数和平台要重新选。
- 建图谱、准备环境和写报告中断后再点重试，会接着用已经做好的部分。推演中途停下不能从那一轮接着跑，已有记录可以直接写报告。
- 出错时说明原因，例如额度用完、密钥失效、模型服务限流。

**报告和项目**

- 报告可以复制、分享、下载。和报告助手、角色的对话存在服务器上，换手机也能看到。
- 项目可以搜索、改名、删除。删除会一并清掉云端图谱、推演记录和报告。
- 安卓 App 可以在推演结束、报告写好或出错时发通知，点开直达项目。

**模型和 Zep**

- 多个模型来源按顺序兜底：一个来源出错或被限流，自动换下一个。推演、报告、对话、环境准备、图谱可以各自设置顺序。
- Vertex Gemini 多把密钥轮换使用，遇到限流按服务端给的时间等待。
- 可以保存多组 Zep 账号，按需切换。

**安全**

- 访问密码用 scrypt 保存，同一地址连错 5 次锁 15 分钟。
- API 密钥在服务器上加密保存，接口不返回明文，日志会遮盖。把模型地址改到另一台主机时要重新填写密钥。

## 部署服务器

需要：一台 Ubuntu 22.04/24.04 x64 服务器（root 权限）、一个指向它的域名（没有域名可以用 `<IP 用短横线连接>.sslip.io`）、开放 80 端口（申请证书时用）和 8443 端口。

Python 依赖和推荐模型约占 2.5 GB 磁盘。一场推演运行或等待采访时约占 1.3 GB 内存（12 个角色时实测）。

登录服务器，运行：

```bash
curl -fsSL https://raw.githubusercontent.com/lu0973-cb02d/mirofish-server-app/main/deploy/server/get.sh | sudo bash -s -- <你的域名>
```

它会申请 HTTPS 证书（第一次会问邮箱和是否同意条款），下载代码，安装 nginx、uv 和 Python 运行环境，构建网页，下载约 1.1 GB 的推荐模型，创建 `mirofish` 用户和系统服务，最后让你设置访问密码（至少 10 位，输入时不显示）。装完用浏览器打开 `https://<你的域名>:8443` 就能登录网页版，手机 App 也填这个地址。

- 80 端口上已经有网站时，先自己申请证书再运行：`apt-get install -y python3-certbot-nginx`，然后 `certbot certonly --nginx -d <你的域名>`。
- 服务器连不上 Hugging Face 时，在命令最后加 `--skip-model` 跳过下载，或在 `/etc/mirofish/studio.env` 里写一行 `HF_ENDPOINT=<镜像地址>` 再运行一次。没有推荐模型也能推演，只是信息流平台会改用随机推荐，角色看到的帖子不按兴趣排。
- 想装自己改过的代码时，在电脑上打包传过去，再安装：

  ```bash
  git archive --format=tar.gz -o mirofish.tgz HEAD
  scp mirofish.tgz deploy/server/install.sh root@<服务器>:/root/
  ssh -t root@<服务器> bash /root/install.sh /root/mirofish.tgz <你的域名>
  ```

加密 API 密钥用的钥匙文件 `/var/lib/mirofish/vault/vault.key` 会在第一次保存密钥时自动生成。丢了它就解不开已保存的密钥，只能重新填写。整机备份里有它。

## 日常维护

装好后服务器上有一个 `mirofish` 命令，运行 `mirofish help` 看全部用法。

### 更新

```bash
mirofish update
```

项目、密钥和密码都会保留。2.0 和更早的版本还没有这个命令，重新运行一次上面的安装命令就行。

- 有任务在跑时会先问你要不要继续。在脚本里自动更新时要加 `--force`，否则会停下。
- 更新会关掉还开着的采访环境，之后要重新推演才能再采访角色。
- 新版本启动不了时会自动换回原来的版本。
- `/etc/mirofish/studio.env` 里你加的设置会保留。nginx 配置会换成新版本自带的；如果你手动改过，原文件会先备份成 `/etc/nginx/mirofish.conf.user-<时间>`。

### 设置

写在 `/etc/mirofish/studio.env`，每行一个，改完运行 `systemctl restart mirofish-studio`（会中断正在跑的任务）。

| 设置 | 作用 | 默认 |
| --- | --- | --- |
| `HF_ENDPOINT` | 下载推荐模型用的镜像地址 | Hugging Face 官网 |
| `MIROFISH_RECSYS_DOWNLOAD_MINUTES` | 开跑时推荐模型还没下载好，最多等几分钟 | 15 |
| `MIROFISH_INTERVIEW_IDLE_MINUTES` | 推演结束后，多少分钟没有采访就关闭采访环境、释放内存。`0` 表示不自动关 | 180 |
| `MIROFISH_AUTOBACKUP_MAX_MB` | 自动备份最多占多少 MB，至少会留 3 份 | 2048 |
| `MF_PRICES` | 设置页估算费用用的单价，写法见[独立工作区部署](deploy/workspace/README.md) | 不估算 |

默认安装 CPU 版 torch，占用小，不需要显卡。要用 NVIDIA 显卡，装好后这样换一次，以后更新会记住。设成 `none` 改回 CPU 版：

```bash
MIROFISH_TORCH_INDEX=https://download.pytorch.org/whl/cu128 \
  mirofish update
```

### 回到旧版本

最近两个旧版本保留在 `/opt/mirofish/app.prev.<时间>`。数据不会跟着退回。

```bash
systemctl stop mirofish-studio
mv /opt/mirofish/app /opt/mirofish/app.new-version
mv /opt/mirofish/app.prev.<时间> /opt/mirofish/app
cp /opt/mirofish/app/deploy/server/mirofish-studio.service /etc/systemd/system/
systemctl daemon-reload && systemctl start mirofish-studio
```

换回 2.0 或更早的版本后，`mirofish` 命令只有 `status`、`logs` 和 `restart` 能用。要再更新，重新运行一次安装命令。

### 换域名

先让新域名指向这台服务器，再用新域名运行一次安装命令，证书会自动申请。之后在 App 里退出登录，填新地址。

### 备份

**整机备份**，用来换服务器或防止硬盘损坏。包含项目、报告、API 密钥、访问密码和设置，不含可以重新下载的模型和 Zep 云端的图谱：

```bash
mirofish backup mirofish-backup.tgz
```

文件里有解开密钥用的钥匙，请存到别的机器上，不要公开。换到新服务器时，在安装命令最后加上 `--restore <备份文件>`，装好就能用原来的密码登录。只能放回到还没有数据的服务器上，不会盖掉已有的数据。

**自动备份**：有变化时每 15 分钟一次，存在 `/var/lib/mirofish/data/record_backups`，最多 20 份。也可以在 App 的设置里手动备份和恢复。它不含 API 密钥，而且和原数据在同一台机器上，不能代替整机备份。

### 卸载

```bash
systemctl disable --now mirofish-studio
rm /etc/systemd/system/mirofish-studio.service && systemctl daemon-reload
rm /etc/nginx/sites-enabled/mirofish /etc/nginx/sites-available/mirofish /etc/nginx/mirofish-proxy.conf
systemctl reload nginx
rm /etc/letsencrypt/renewal-hooks/deploy/mirofish-nginx-reload.sh
rm -rf /opt/mirofish /etc/mirofish /usr/local/bin/mirofish
```

项目、报告、备份和密钥都在 `/var/lib/mirofish`。确定不再需要后再删除它，并运行 `userdel mirofish`。

## 手机 App

### 打包

需要：Node.js 22 以上、JDK 17 以上、Android SDK（compileSdk 35）。

```powershell
cd mobile
npm ci
npm run build
npx cap sync android
cd android
.\gradlew.bat assembleRelease
```

- 想让 App 第一次打开时自动填好服务器地址，可以在 `mobile/.env.local` 写一行 `VITE_DEFAULT_SERVER=https://<你的域名>:8443`。这个文件不会进代码仓库。
- 发布签名从 `%USERPROFILE%\.mirofish-android\keystore.properties` 读取（字段：`storeFile`、`storePassword`、`keyAlias`、`keyPassword`），同样放在仓库外。没有这个文件时可以用 `assembleDebug` 打测试包。

### 第一次使用

1. 打开 App，填服务器地址（例如 `mirofish.example.com:8443`）和访问密码。也可以先在浏览器里登录，在“设置”里显示连接二维码，用 App 登录页识别。二维码只含地址，密码要另外输入。
2. 在“设置”里添加模型来源（任意 OpenAI 兼容接口，或 Vertex Gemini）和 Zep 连接。第一个会自动选用；加了更多模型来源后，可以排好使用顺序。
3. 启动推演引擎，然后就可以新建推演了。
4. 第一次新建推演时，App 会问是否允许通知（安卓 12 及以下不用问）。推演提醒默认打开，可以在“设置”里关掉。App 在后台约每 2 分钟查一次，最多盯 48 小时。很久没打开 App 时，安卓会限制它在后台跑的次数，提醒可能晚二十几分钟到几小时。

## 数据与隐私

- 所有项目、推演记录、报告都在服务器的 `/var/lib/mirofish/data`，不会上传到别处（模型和 Zep 调用除外）。
- 代码仓库里不包含任何密钥、密码、推演记录、上传资料、运行日志和服务器地址；提交问题前请先去掉这些内容。

## 开发与测试

```powershell
uv sync --project backend --frozen
uv run --project backend --frozen python -m pytest -q
npm ci --prefix mobile
npm --prefix mobile test
```

后端测试用假的模型和假的 Zep 走完整条流程，包括中断、重启、限流和重新推演，不会产生费用。

## 许可证与上游来源

仓库主体按 [GNU AGPL-3.0](./LICENSE) 发布，保留上游版权与许可证声明；第三方依赖按各自许可证分发。改动说明见 [NOTICE.md](./NOTICE.md)，采用的上游源码快照见 [source_info.json](./source_info.json)。

AGPL-3.0 要求：如果你把修改后的程序通过网络提供给别人使用，需要同时提供对应的源代码。

问题反馈请到[本仓库 Issues](https://github.com/lu0973-cb02d/mirofish-server-app/issues)。
