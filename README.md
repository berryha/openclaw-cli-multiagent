# OpenClaw CLI 工具

OpenClaw 配置管理命令行工具，支持创建、查询、修改、删除、验证、应用配置。

## 功能概述

- **跨平台**：Windows / Linux / macOS 兼容
- **零依赖**：仅使用 Python 标准库 (3.8+)
- **自包含**：单文件，不依赖其他项目文件

## 7 个命令

| 命令 | 说明 |
|------|------|
| `env` | 从正式环境 (`~/.openclaw/openclaw.json`) 提取环境变量到 `.env.current` |
| `create` | 交互式创建配置示例 (`openclaw.example.json` + `.env.example`) |
| `apply` | 将示例配置合并应用到正式环境，生成 `openclaw.json` |
| `list` | 列出示例配置内容 |
| `add-channel` | 添加 N 个机器人到指定通道 |
| `delete-bot` | 删除指定机器人 |
| `delete-channel` | 删除整个通道及所有关联机器人 |

## 支持的通道

- 钉钉 (dingtalk)
- 飞书 (feishu)
- Telegram

## 使用方法

### 默认流程

不带参数时，按顺序执行 `env -> create -> apply`：

```bash
python openclaw_cli.py
```

### 单独使用命令

```bash
# 1. 提取当前配置到 .env.current
python openclaw_cli.py env

# 2. 创建示例配置文件
python openclaw_cli.py create

# 3. 编辑 .env.example 填入实际 API Key

# 4. 应用到正式环境
python openclaw_cli.py apply -y

# 列出配置
python openclaw_cli.py list

# 添加机器人：add-channel <通道> <数量>
python openclaw_cli.py add-channel dingtalk 2

# 删除机器人：delete-bot <agent_id>
python openclaw_cli.py delete-bot dt_bot1
python openclaw_cli.py delete-bot dt_bot1,dt_bot2

# 删除整个通道
python openclaw_cli.py delete-channel dingtalk
```

## 统一原则

配置管理遵循以下流程：

```
1. env     -> 从正式环境提取配置到 .env.current
2. create  -> 交互式创建示例文件
3. 改 .env.example -> 手动填写实际 API Key 和凭证
4. apply   -> 应用到正式环境
```

## 环境变量说明

### 模型 API

| 变量名 | 说明 |
|--------|------|
| `DEEPSEEK_API_KEY` | DeepSeek API 密钥 |
| `DASHSCOPE_API_KEY` | 阿里云 DashScope 密钥 |
| `HUNYUAN_API_KEY` | 腾讯混元 API 密钥 |
| `SILICONFLOW_API_KEY` | SiliconFlow API 密钥 |
| `ZHIPU_API_KEY` | 智谱 API 密钥 |
| `OLLAMA_API_KEY` | Ollama 本地密钥 (默认: `ollama-local`) |
| `CURSOR_API_KEY` | Cursor 本地密钥 (默认: `local`) |

### 通道凭证

**钉钉 (DingTalk)**:
- `DINGTALK_BOT{n}_APPKEY`
- `DINGTALK_BOT{n}_SECRET`

**飞书 (Feishu)**:
- `FEISHU_BOT{n}_APPID`
- `FEISHU_BOT{n}_SECRET`

**Telegram**:
- `TELEGRAM_BOT{n}_TOKEN`

### Agent 配置

| 变量名 | 说明 |
|--------|------|
| `AGENT_{通道}_BOT{n}_ID` | Agent ID |
| `AGENT_{通道}_BOT{n}_NAME` | Agent 名称 |

### 网关

| 变量名 | 说明 |
|--------|------|
| `OPENCLAW_GATEWAY_TOKEN` | 网关鉴权 Token |

## 注意事项

1. **env 命令**：`env` 命令从 `~/.openclaw/openclaw.json` 提取配置，**不读取 `~/.env`** 文件
2. **敏感信息**：`.env` 文件包含敏感信息，请勿提交到仓库
3. **备份**：脚本会自动备份已有配置文件

## 示例

### 创建新配置

```bash
# 提取当前配置
python openclaw_cli.py env

# 交互式创建示例
python openclaw_cli.py create
# 选择通道和机器人数量

# 编辑 .env.example
# 填入实际的 API Key 和凭证

# 应用配置
python openclaw_cli.py apply -y
```

### 添加更多机器人

```bash
python openclaw_cli.py add-channel feishu 3
```

### 删除机器人

```bash
python openclaw_cli.py delete-bot dt_bot1
```
