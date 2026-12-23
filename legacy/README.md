# 停用的部署文件

这里是早期的部署文件：`deploy_server.sh` 和 `docker-compose.yml` 装的是上游原版 MiroFish（不是本项目的代码），`Dockerfile` 以开发模式运行前后端。

不要再用它们：3000 和 5001 端口直接对外开放，没有登录密码和 HTTPS，任何人都能访问并消耗你的模型额度。

现在服务器部署请用 `deploy/server/install.sh`，Docker 部署请用 `deploy/workspace/start.sh`。
