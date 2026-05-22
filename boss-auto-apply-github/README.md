# boss-auto-apply

BOSS 直聘本地自动求职助手：自动筛选岗位、发送招呼语、监听 HR 未读消息、用 AI 生成回复、按策略发送在线简历。

> Forked from [binjiahao123/boss-auto-apply](https://gitee.com/binjiahao123/boss-auto-apply)

## 功能特性

- **自动投递**：按关键词搜索，匹配度打分，自动打招呼
- **AI 聊天**：监听 HR 未读消息，用 DeepSeek/Qwen 生成回复
- **简历策略**：智能发送在线简历
- **本地看板**：Web UI 查看投递状态

## 快速开始

### 1. 安装依赖

```bash
pip install DrissionPage pyyaml fonttools brotli requests
```

### 2. 配置

编辑 `config.yaml`：
- `search.keywords`：搜索关键词
- `search.salary_min_k`：薪资下限（K）
- `greetings`：招呼语模板

编辑 `env.local.ps1`：
- `BOSS_QWEN_API_KEY`：你的 API key

### 3. 运行

```bash
# 登录
python main.py --login

# 投递
python main.py --run --limit 10

# 监听 HR 消息
python main.py --chat-watch --interval 180
```

## 目录结构

```
boss-auto-apply/
├── main.py              # 主入口
├── search.py            # 岗位搜索与筛选
├── apply.py             # 投递逻辑
├── ai_reply.py          # AI 回复生成
├── chat_monitor.py      # HR 消息监听
├── config.yaml          # 配置文件
├── env.local.ps1        # API key（请勿提交）
└── data/                # 运行时数据
```

## License

MIT License

## 致谢

- 原项目：[binjiahao123/boss-auto-apply](https://gitee.com/binjiahao123/boss-auto-apply)
