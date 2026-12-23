# 停用的文件

这里的文件都不再使用，留着只为查旧做法。

## 部署

`deploy_server.sh` 和 `docker-compose.yml` 装的是上游原版 MiroFish（不是本项目的代码），`Dockerfile` 以开发模式运行前后端。

不要再用这几个：3000 和 5001 端口直接对外开放，没有登录密码和 HTTPS，任何人都能访问并消耗你的模型额度。

现在服务器部署请用 `deploy/server/install.sh`，Docker 部署请用 `deploy/workspace/start.sh`。

## Windows 打包

`desktop/`、`packaging/` 和 `scripts/` 是早期两套桌面壳和打包脚本，按原来的目录存放。现在的入口是 `desktop/main.cjs`、`desktop/electron-builder.*.json` 和 `scripts/stage-full-runtime.py`，步骤见 `packaging/WINDOWS_PACKAGING.md`。

## 网页

`frontend/` 里是旧首页 `Home.vue`、旧流程页 `Process.vue` 和旧历史记录 `HistoryDatabase.vue`。现在的入口见 `frontend/src/router/index.js`：工作台是 `StudioView.vue`，新建是 `NewSimulationView.vue`，流程是 `MainView.vue`。
