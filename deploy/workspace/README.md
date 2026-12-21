# 每人一个工作区

适合有 Docker Compose v2 和 HTTPS 反向代理的 Linux 服务器。每个用户分配唯一的工作区名、域名和回环端口。每个实例有独立的密码、登录令牌、引擎、模型配置、备份和数据卷。一个实例内所有登录者共享管理权限。请为不同用户配置不同的模型和 Zep 凭据，远端服务中的数据隔离取决于相应账号。

## 首次安装

从仓库根目录运行，按终端提示设置密码。首次下载 Python 依赖需要较多磁盘空间和网络流量。

~~~sh
bash deploy/workspace/start.sh alice alice.example.org 18101
bash deploy/workspace/start.sh bob bob.example.org 18102
~~~

将已有 HTTPS 代理指向对应的回环端口并保留 Host。以 Caddy 为例，域名应事先解析到主机。

~~~caddy
alice.example.org {
    reverse_proxy 127.0.0.1:18101
}
bob.example.org {
    reverse_proxy 127.0.0.1:18102
}
~~~

访问 https://alice.example.org/studio-health 检查服务。浏览器打开域名首页登录，进入“设置”管理模型、Zep 和引擎。点击“显示连接二维码”，在新版 Android 登录页拍照或选择图片。二维码只包含 HTTPS 地址，核对域名后另行输入密码。手机和浏览器同用一个工作区。

在手机推演进行中点击“推演结束时通知我”，允许通知。Android WorkManager 联网后轮询，结束、失败或停止时提醒。系统省电、强行停止、登录过期或超过 150 次重试可能延迟或中止提醒。退出账号会取消提醒。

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

重新执行 start.sh 会重置密码并撤销旧登录。升级前停止推演，停止实例后备份整个 mf-alice_state 卷，包含 data 和 vault，两者需一同恢复并限制访问。不要使用 down -v 删除持久卷。原有 systemd 部署继续可用，数据不会自动迁移到容器。
