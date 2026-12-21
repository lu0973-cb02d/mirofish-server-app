# 贡献指南

欢迎帮助改进 MiroFish 服务器与手机 App 衍生版。

## 提交问题

请提供：

- 项目版本或提交号
- Ubuntu、Python、Node.js 和 Android 版本
- 部署方式和复现步骤
- 预期结果与实际结果
- 脱敏后的日志或截图

请先删除 API Key、访问密码、证书私钥、服务器地址、推演资料和用户数据。

## 提交代码

后端改动提交前运行：

```bash
uv sync --project backend --frozen
uv run --project backend --frozen python -m pytest -q
```

涉及部署、安全、模型路由、任务恢复或数据存储的改动，请同时更新部署文档和恢复说明。