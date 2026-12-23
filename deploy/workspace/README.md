# 每人一个工作区

适合有 Docker Compose v2 和 HTTPS 反向代理的 Linux 服务器。每个用户分配唯一的工作区名、域名和回环端口。每个实例有独立的密码、登录令牌、引擎、模型配置、备份和数据卷。一个实例内所有登录者共享管理权限。请为不同用户配置不同的模型和 Zep 凭据，远端服务中的数据隔离取决于相应账号。

## 首次安装

从仓库根目录运行，按终端提示设置密码。首次会下载 Python 依赖和约 1.1 GB 的推荐模型。

~~~sh
bash deploy/workspace/start.sh alice alice.example.org 18101
bash deploy/workspace/start.sh bob bob.example.org 18102
~~~

服务器连不上 Hugging Face 时，先执行 `export HF_ENDPOINT=<镜像地址>` 再运行，或在命令最后加 `--skip-model` 跳过下载。没有推荐模型也能推演，只是信息流平台会改用随机推荐。

将已有 HTTPS 代理指向对应的回环端口，保留 Host，并发送 `X-Forwarded-For`。密码连错 5 次会按来源地址锁 15 分钟；没有 `X-Forwarded-For` 时所有人算同一个来源，会一起被锁。Caddy 默认就会发送。以 Caddy 为例，域名应事先解析到主机。

~~~caddy
alice.example.org {
    reverse_proxy 127.0.0.1:18101
}
bob.example.org {
    reverse_proxy 127.0.0.1:18102
}
~~~

访问 https://alice.example.org/studio-health 检查服务。浏览器打开域名首页登录，进入“设置”管理模型、Zep 和引擎。点击“显示连接二维码”，在新版 Android 登录页拍照或选择图片。二维码只包含 HTTPS 地址，核对域名后另行输入密码。手机和浏览器同用一个工作区。

在手机 App 的“设置”里打开“推演提醒”，允许通知。App 在后台约每 2 分钟查一次，最多盯 48 小时，在准备好、推演结束、报告写好或出错时提醒。系统省电、强行停止 App 或登录过期时，提醒可能延迟或收不到。退出账号会取消提醒。

## 用量与更新

设置页显示系统 CPU、内存和数据盘余量，容器内读数可能反映宿主机。只统计经本地路由器成功返回的调用，按配置的模型名汇总。费用用当前输入和输出单价重新估算全部已知用量，不包含缺失用量、缓存差价、失败请求或 Zep 费用。以供应商账单为准。

以下示例更新 alice 工作区，单价为示例值，单位为美元每百万 token。未设置价格时只展示用量。请将环境配置保存在仓库之外。

~~~sh
cd deploy/workspace
export MF_HOST=alice.example.org MF_PORT=18101
export MF_PRICES='{"example-model":[1.5,6]}'
docker compose -p mf-alice up -d --build --force-recreate --wait
docker compose -p mf-alice ps
~~~

更新前请先在 App 里确认没有任务在跑：重建容器会中断它们。推演会先保存已有记录再停下，最多等 3 分钟，之后可以直接写报告或重新推演；还开着的采访环境会关闭。

重新执行 start.sh 会重置密码并撤销旧登录。升级前停止实例，备份整个 mf-alice_state 卷，包含 data 和 vault，两者需一同恢复并限制访问。不要使用 down -v 删除持久卷。原有 systemd 部署继续可用，数据不会自动迁移到容器。
