<!-- star-first-impression -->

> **一句话了解这个项目**
> 
> 这是 MiroFish 的个人衍生部署方案。它让你在自己的 Linux 服务器上运行推演引擎，并用 Android App 完成资料上传、图谱构建、推演、报告、对话和角色采访。
>
> **适合** 想自己掌握数据、模型配置和部署环境的个人或小团队。项目不是上游 MiroFish 的官方发行版，使用前请先阅读部署和安全说明。
>
> **最快开始** 先按下方部署步骤运行服务端，再构建 mobile/ 中的 Android App。欢迎反馈部署问题和可复现的功能缺陷。

# MiroFish 服务器 + 手机 App

[English overview](README_EN.md)

把 [MiroFish](https://github.com/666ghj/MiroFish)（群体智能推演引擎）部署到自己的 Linux 服务器上，用安卓手机远程完成整套推演：

上传资料 → 生成本体 → 构建图谱 → 准备推演环境 → 多智能体推演 → 生成分析报告 → 和报告助手对话、采访推演里的角色。

> 本项目是基于上游 MiroFish 的个人衍生版，不是官方发行版。早期的 Windows 桌面版说明见 [docs/WINDOWS_DESKTOP.md](./docs/WINDOWS_DESKTOP.md)。

## 架构

```
安卓 App ──HTTPS:8443──▶ nginx ──▶ 工作台 local_studio (127.0.0.1:3888)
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

- **手机端全流程**：新建推演、看进度、看图谱、看推演动态、读报告、对话和采访；页面先显示缓存，后台再刷新。
- **多个模型来源按顺序兜底**：一个来源出错或被限流，自动换下一个；出错的来源会暂停一会儿再试。
- **按工作选模型**：推演、报告生成、对话、环境准备、图谱/本体可以各自设置模型顺序，没设置的沿用默认顺序。
- **Vertex Gemini 多密钥**：多把密钥轮换使用，遇到限流按服务端给的等待时间重试。
- **多个 Zep 账号**：可以添加多组，按需切换。
- **中断后能接着做**：图谱构建中断后再点“重试”，会接着用 Zep 已处理好的结果；服务重启后自动修正卡住的推演状态。
- **安全**：访问密码用 scrypt 保存；同一地址连错 5 次锁 15 分钟；API 密钥在服务器上加密保存，接口不返回明文；日志会遮盖密钥。

## 部署服务器

需要：一台 Ubuntu 22.04/24.04 x64 服务器（root 权限）、一个指向它的域名（没有域名可以用 `<IP 用短横线连接>.sslip.io`）、开放 80 端口（申请证书时用）和 8443 端口。

1. 申请 HTTPS 证书：

   ```bash
   apt-get install -y certbot
   certbot certonly --standalone -d <你的域名>
   ```

2. 在电脑上打包代码，传到服务器：

   ```bash
   git archive --format=tar.gz -o mirofish.tgz HEAD
   scp mirofish.tgz root@<服务器>:/root/
   ```

3. 在服务器上安装（会安装 nginx、uv 和 Python 运行环境，创建 `mirofish` 用户和系统服务）：

   ```bash
   mkdir -p /root/mf-src && tar -xzf /root/mirofish.tgz -C /root/mf-src
   bash /root/mf-src/deploy/server/install.sh /root/mirofish.tgz <你的域名>
   ```

   再次运行同样的命令就是更新；旧程序会保留为 `/opt/mirofish/app.prev.<时间>`。

4. 设置访问密码（至少 10 位，输入时不显示）：

   ```bash
   sudo -u mirofish env MIROFISH_DATA_ROOT=/var/lib/mirofish/data \
     /opt/mirofish/app/backend/.venv/bin/python -m local_studio.remote_auth set-password
   ```

5. 检查：`curl https://<你的域名>:8443/studio-health` 应返回服务名和版本。

加密 API 密钥用的钥匙文件 `/var/lib/mirofish/vault/vault.key` 会在第一次保存密钥时自动生成。**请单独备份它**，丢了就解不开已保存的密钥，只能重新填写。

## 手机 App

### 打包

需要：Node.js 22 以上、JDK 17 以上、Android SDK（compileSdk 35）。

```powershell
cd mobile
npm ci
npx vite build
npx cap sync android
cd android
.\gradlew.bat assembleRelease
```

- 想让 App 第一次打开时自动填好服务器地址，可以在 `mobile/.env.local` 写一行 `VITE_DEFAULT_SERVER=https://<你的域名>:8443`。这个文件不会进代码仓库。
- 发布签名从 `%USERPROFILE%\.mirofish-android\keystore.properties` 读取（字段：`storeFile`、`storePassword`、`keyAlias`、`keyPassword`），同样放在仓库外。没有这个文件时可以用 `assembleDebug` 打测试包。

### 第一次使用

1. 打开 App，填服务器地址（例如 `mirofish.example.com:8443`）和访问密码。
2. 在“设置”里添加模型来源（任意 OpenAI 兼容接口，或 Vertex Gemini）和 Zep 连接，并排好模型顺序。
3. 启动推演引擎，然后就可以新建推演了。

## 数据与隐私

- 所有项目、推演记录、报告都在服务器的 `/var/lib/mirofish/data`，不会上传到别处（模型和 Zep 调用除外）。
- 代码仓库里不包含任何密钥、密码、推演记录、上传资料、运行日志和服务器地址；提交问题前请先去掉这些内容。

## 开发与测试

```powershell
uv sync --project backend --frozen
uv run --project backend --frozen python -m pytest -q
```

测试覆盖工作台登录与配置、模型路由与兜底、Vertex 限流重试、Zep 构建续接、推演状态修正等。

## 许可证与上游来源

仓库主体按 [GNU AGPL-3.0](./LICENSE) 发布，保留上游版权与许可证声明；第三方依赖按各自许可证分发。改动说明见 [NOTICE.md](./NOTICE.md)，采用的上游源码快照见 [source_info.json](./source_info.json)。

AGPL-3.0 要求：如果你把修改后的程序通过网络提供给别人使用，需要同时提供对应的源代码。

问题反馈请到[本仓库 Issues](https://github.com/lu0973-cb02d/mirofish-server-app/issues)。
