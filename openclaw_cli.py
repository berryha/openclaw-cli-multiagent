#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OpenClaw 配置管理 CLI 工具
支持: 创建、查询、修改、删除、验证、应用配置

仅 7 个命令: env, create, apply, list, add-channel, delete-bot, delete-channel。
用户只手动修改 .env.example；openclaw.example.json 由程序自动生成。
统一原则: 1.env 2.create 3.改 .env.example 4.apply

特性:
  • 跨平台: Windows/Linux/macOS 兼容
  • 零依赖: 仅使用 Python 标准库 (3.8+)
  • 自包含: 单文件，不依赖其他项目文件
  • 默认: 不带参数时按顺序执行 env -> create -> apply

用法:
  python openclaw_cli.py              # 默认顺序执行: env -> create -> apply
  python openclaw_cli.py --help       # 查看所有命令与统一原则
  python openclaw_cli.py env          # 1. 获取当前配置
  python openclaw_cli.py create       # 2. 创建示例文件
  python openclaw_cli.py apply        # 4. 一键应用到正式环境

作者: AI Assistant
日期: 2026-03-08
"""

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

# 通道顺序与显示名（用于 ENV 输出分组）
CHANNEL_ORDER = (
    ("dt", "钉钉", "DINGTALK"),
    ("feishu", "飞书", "FEISHU"),
    ("tg", "Telegram", "TELEGRAM"),
)
# 通道排序下标，与 CHANNEL_ORDER 一致（agents、bindings 按此顺序排）
CHANNEL_ORDER_INDEX = {"dingtalk": 0, "feishu": 1, "telegram": 2}

# 通道类型列表（与 README 一致：钉钉、飞书、Telegram）
CHANNEL_KEYS = ("dingtalk", "feishu", "telegram")

# 规范化 agent 前缀 -> 环境变量前缀（如 dt -> DT，用于 AGENT_DT_BOT1_ID）
PREFIX_TO_AGENT_ENV = {"dt": "DT", "feishu": "FEISHU", "tg": "TG"}

# 通道类型 -> 环境变量前缀（dingtalk -> DT）
CHANNEL_TYPE_TO_AGENT_ENV = {"dingtalk": "DT", "feishu": "FEISHU", "telegram": "TG"}

# 模型 provider 顺序（与 ENV 模型 API 顺序一致）
MODEL_PROVIDER_ORDER = ("deepseek", "dashscope", "hunyuan", "siliconflow", "zhipu", "ollama", "cursor-local")


def _reorder_models_providers(config_data: Dict[str, Any]) -> None:
    """将 config_data.models.providers 按 MODEL_PROVIDER_ORDER 重排，未在列表中的 provider 排在末尾。"""
    models = config_data.get("models") or {}
    providers = models.get("providers") or {}
    if not providers:
        return
    ordered = {k: providers[k] for k in MODEL_PROVIDER_ORDER if k in providers}
    for k in providers:
        if k not in ordered:
            ordered[k] = providers[k]
    models["providers"] = ordered


def _confirm_yes(question: str, skip: bool = False, prefix: Optional[str] = None, default_yes: bool = False) -> bool:
    """交互确认。skip=True 时直接返回 True；否则可先打印 prefix，再问 question。
    default_yes=False: 仅 y/yes 为 True，直接回车为 False ([y/N])。
    default_yes=True: 直接回车或 y/yes 为 True，仅 n/no 为 False ([Y/n])。"""
    if skip:
        return True
    if prefix:
        print(prefix)
    raw = input(question).strip().lower()
    if default_yes:
        return raw not in ("n", "no")  # 直接回车或 y/yes 为 True
    return raw in ("y", "yes")


def _strip_env_value(value: str) -> str:
    """去掉 ENV 值首尾的单引号或双引号"""
    v = value.strip()
    if (len(v) >= 2 and v[0] == v[-1] and v[0] in '"\''):
        return v[1:-1]
    return v


def _get_bot_num_from_key(key: str) -> int:
    """从 AGENT_DT_BOT1_ID 类 key 中解析 bot 编号"""
    try:
        return int(key.split("_BOT")[1].split("_")[0])
    except (ValueError, IndexError):
        return 0


def _bot_num_from_agent_id(agent_id: str, norm_agent: str) -> int:
    """从 agent_id 或 norm_agent（如 dt_bot4）解析 bot 编号，用于提取时正确对应 DINGTALK_BOTn_*。"""
    try:
        s = (agent_id or "").replace("${", "").replace("}", "").strip()
        if s.startswith("AGENT_") and "_BOT" in s:
            return _get_bot_num_from_key(s)
        if "_bot" in (norm_agent or ""):
            return int(norm_agent.split("_bot")[1].split("_")[0])
    except (ValueError, IndexError):
        pass
    return 0


def _normalize_agent_id(agent_id: str) -> str:
    """将 Agent ID 规范化为可比较形式：${AGENT_DT_BOT1_ID} -> dt_bot1"""
    s = agent_id.replace("${", "").replace("}", "").strip()
    if s.startswith("AGENT_") and s.endswith("_ID"):
        inner = s[6:-3]  # 去掉 AGENT_ 和 _ID，得到如 DT_BOT1
        return inner.lower()  # dt_bot1
    return agent_id.lower()


def _agent_sort_key_by_channel(norm_agent_id: str) -> tuple:
    """返回 (通道顺序下标, bot编号)，用于 agents/bindings 按通道顺序排序。与 CHANNEL_ORDER 一致。"""
    prefix_to_idx = {"dt": 0, "feishu": 1, "tg": 2}
    if "_bot" not in norm_agent_id or len(norm_agent_id.split("_bot")) != 2:
        return (999, 0)
    prefix, num_str = norm_agent_id.split("_bot", 1)
    try:
        bot_num = int(num_str.split("_")[0])
    except ValueError:
        return (999, 0)
    ch_idx = prefix_to_idx.get(prefix.lower(), 999)
    return (ch_idx, bot_num)


def _bot_counts_from_env_file(env_path: Path) -> Dict[str, int]:
    """从 .env 文件中解析各通道的 bot 数量（按 AGENT_XX_BOTn_ID 键）。返回 channel_type -> 数量。"""
    counts: Dict[str, int] = {}
    prefix_to_channel = {"dt": "dingtalk", "feishu": "feishu", "tg": "telegram"}
    if not env_path.exists():
        return counts
    env_vars = _parse_env_file(env_path)
    for key in env_vars:
        if not key.startswith("AGENT_") or not key.endswith("_ID") or "ACCOUNT" in key:
            continue
        try:
            # AGENT_DT_BOT1_ID -> prefix=dt, num=1
            parts = key.split("_BOT", 1)
            if len(parts) != 2:
                continue
            prefix = parts[0].replace("AGENT_", "").lower()
            num_str = parts[1].split("_")[0]
            num = int(num_str)
            ch = prefix_to_channel.get(prefix)
            if ch is not None:
                counts[ch] = max(counts.get(ch, 0), num)
        except (ValueError, IndexError):
            continue
    return counts


def _sync_example_from_env_current(manager: "OpenClawManager", cwd: Path, example_json: Path, example_env: Path) -> bool:
    """根据 .env.current 中各通道 bot 数量对 example 做多删少补，并保存。manager 需已 load_config(example)。"""
    env_current = cwd / ".env.current"
    counts = _bot_counts_from_env_file(env_current)
    if not counts:
        return False
    for ch in CHANNEL_KEYS:
        target = counts.get(ch, 0)
        manager.sync_channel_to_count(ch, target, env_current_counts=counts)
    manager.config.save(str(example_json), str(example_env))
    return True


def _existing_bot_nums_from_json(json_path: Path, channel_type: str) -> Set[int]:
    """从已应用的 openclaw.json 中读取该通道已有 bot 编号（用于 add-channel 时获取当前配置）。"""
    if channel_type not in OpenClawConfig.CHANNEL_TYPES:
        return set()
    prefix = OpenClawConfig.CHANNEL_TYPES[channel_type]["prefix"]
    nums = set()
    if not json_path.exists():
        return nums
    try:
        with open(json_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return nums
    for b in data.get("bindings", []):
        if b.get("match", {}).get("channel") != channel_type:
            continue
        aid = b.get("agentId") or ""
        norm = _normalize_agent_id(aid)
        if norm.startswith(f"{prefix}_bot") and len(norm.split("_bot")) == 2:
            try:
                nums.add(int(norm.split("_bot")[1]))
            except ValueError:
                pass
    return nums


def _resolve_display(value: str, env_data: Dict[str, str]) -> str:
    """将字符串中的 ${VAR} 替换为 env_data 中的实际值，用于 list 显示。未找到则保留占位符。"""
    if not value or not isinstance(value, str):
        return value

    def replace_one(match):
        var_name = match.group(1)
        return env_data.get(var_name, match.group(0))

    return re.sub(r"\$\{([^}]+)\}", replace_one, value)


def _name_env_var_from_id(placeholder_id: str) -> str:
    """从占位符 ID（如 ${AGENT_DT_BOT1_ID} 或 ${AGENT_TG_BOT1_ID}）推导 NAME 环境变量名，返回占位符 ${AGENT_xxx_NAME}。"""
    s = placeholder_id.replace("${", "").replace("}", "").strip()
    if not s.startswith("AGENT_"):
        return placeholder_id
    if s.endswith("_ID"):
        name_var = s.replace("_ID", "_NAME")
    elif s.endswith("_ACCOUNT_ID"):
        name_var = s.replace("_ACCOUNT_ID", "_NAME")
    else:
        name_var = s + "_NAME"
    return f"${{{name_var}}}"


def _default_account_name(account_id: str) -> str:
    """根据 account_id 生成 name 字段值：使用环境变量占位符，如 ${AGENT_DT_BOT1_NAME}。"""
    return _name_env_var_from_id(account_id)


def _default_agent_name(agent_id: str) -> str:
    """根据 agent_id 生成 name 字段值：使用环境变量占位符，如 ${AGENT_DT_BOT1_NAME}，与 account 一致。"""
    return _name_env_var_from_id(agent_id)


def _convert_config_to_example_placeholders(config_data: Dict[str, Any]) -> None:
    """将 config_data 中可替换为 .env.example 占位符的字段统一为 ${VAR} 形式，供保存 openclaw.example.json 使用。"""
    # models.providers.*.apiKey
    provider_key_var = {
        "deepseek": "DEEPSEEK_API_KEY",
        "dashscope": "DASHSCOPE_API_KEY",
        "hunyuan": "HUNYUAN_API_KEY",
        "siliconflow": "SILICONFLOW_API_KEY",
        "zhipu": "ZHIPU_API_KEY",
        "ollama": "OLLAMA_API_KEY",
        "cursor-local": "CURSOR_API_KEY",
    }
    providers = config_data.get("models", {}).get("providers", {})
    for pname, var in provider_key_var.items():
        if pname in providers and isinstance(providers[pname], dict):
            providers[pname]["apiKey"] = f"${{{var}}}"
    # gateway.auth.token
    gw = config_data.get("gateway", {}) or {}
    if isinstance(gw, dict):
        auth = gw.get("auth", {}) or {}
        if isinstance(auth, dict):
            auth["token"] = "${OPENCLAW_GATEWAY_TOKEN}"
    # agents.list: id -> ${AGENT_XX_BOTn_ID}, name -> ${AGENT_XX_BOTn_NAME}, workspace -> path with placeholder
    agents = config_data.get("agents", {}).get("list", [])
    for agent in agents:
        if not isinstance(agent, dict):
            continue
        aid = agent.get("id", "")
        norm = _normalize_agent_id(aid)
        if "_bot" in norm and len(norm.split("_bot")) == 2:
            prefix, num_str = norm.split("_bot", 1)
            try:
                bot_num = int(num_str.split("_")[0])
            except ValueError:
                continue
            p = PREFIX_TO_AGENT_ENV.get(prefix.lower(), prefix.upper())
            agent["id"] = f"${{AGENT_{p}_BOT{bot_num}_ID}}"
            agent["name"] = f"${{AGENT_{p}_BOT{bot_num}_NAME}}"
            agent["workspace"] = (Path.home() / ".openclaw" / f"workspace-${{AGENT_{p}_BOT{bot_num}_ID}}").as_posix()
    # bindings: agentId, match.accountId
    for b in config_data.get("bindings", []):
        if not isinstance(b, dict):
            continue
        aid = b.get("agentId", "")
        norm = _normalize_agent_id(aid)
        if "_bot" in norm and len(norm.split("_bot")) == 2:
            prefix, num_str = norm.split("_bot", 1)
            try:
                bot_num = int(num_str.split("_")[0])
            except ValueError:
                continue
            p = PREFIX_TO_AGENT_ENV.get(prefix.lower(), prefix.upper())
            b["agentId"] = f"${{AGENT_{p}_BOT{bot_num}_ID}}"
            match = b.get("match", {}) or {}
            if isinstance(match, dict):
                match["accountId"] = f"${{AGENT_{p}_BOT{bot_num}_ID}}"
    # channels.*.accounts: 键与内部字段改为占位符
    channels = config_data.get("channels", {}) or {}
    for ch_type, ch_cfg in list(channels.items()):
        if not isinstance(ch_cfg, dict):
            continue
        accounts = ch_cfg.get("accounts", {}) or {}
        if not accounts:
            continue
        new_accounts = {}
        for acc_key, acc_val in accounts.items():
            if not isinstance(acc_val, dict):
                continue
            norm = _normalize_agent_id(acc_key)
            if "_bot" not in norm or len(norm.split("_bot")) != 2:
                continue
            prefix, num_str = norm.split("_bot", 1)
            try:
                bot_num = int(num_str.split("_")[0])
            except ValueError:
                continue
            p = PREFIX_TO_AGENT_ENV.get(prefix.lower(), prefix.upper())
            placeholder_key = f"${{AGENT_{p}_BOT{bot_num}_ID}}"
            new_acc = {"enabled": acc_val.get("enabled", True), "name": f"${{AGENT_{p}_BOT{bot_num}_NAME}}"}
            if ch_type == "dingtalk":
                new_acc["clientId"] = f"${{DINGTALK_BOT{bot_num}_APPKEY}}"
                new_acc["clientSecret"] = f"${{DINGTALK_BOT{bot_num}_SECRET}}"
            elif ch_type == "feishu":
                new_acc["appId"] = f"${{FEISHU_BOT{bot_num}_APPID}}"
                new_acc["appSecret"] = f"${{FEISHU_BOT{bot_num}_SECRET}}"
            elif ch_type == "telegram":
                new_acc["botToken"] = f"${{TELEGRAM_BOT{bot_num}_TOKEN}}"
            new_accounts[placeholder_key] = new_acc
        ch_cfg["accounts"] = new_accounts
    # tools.agentToAgent.allow
    allow = config_data.get("tools", {}).get("agentToAgent", {}).get("allow", [])
    if isinstance(allow, list):
        new_allow = []
        for aid in allow:
            norm = _normalize_agent_id(aid)
            if "_bot" in norm and len(norm.split("_bot")) == 2:
                prefix, num_str = norm.split("_bot", 1)
                try:
                    bot_num = int(num_str.split("_")[0])
                except ValueError:
                    new_allow.append(aid)
                    continue
                p = PREFIX_TO_AGENT_ENV.get(prefix.lower(), prefix.upper())
                new_allow.append(f"${{AGENT_{p}_BOT{bot_num}_ID}}")
            else:
                new_allow.append(aid)
        config_data.setdefault("tools", {})["agentToAgent"]["allow"] = new_allow


def _ensure_account_names(config_data: Dict[str, Any]) -> None:
    """确保 config_data.channels 下每个 account 都有 name 字段（缺失则写默认值）。"""
    channels = config_data.get("channels") or {}
    for ch_type, ch_config in channels.items():
        accounts = ch_config.get("accounts") or {}
        for acc_id, acc_config in accounts.items():
            if isinstance(acc_config, dict) and "name" not in acc_config:
                acc_config["name"] = _default_account_name(acc_id)


def _ensure_agent_names(config_data: Dict[str, Any]) -> None:
    """确保 config_data.agents.list 下每个 agent 都有 name 字段，与对应 account 命名一致。"""
    agents = config_data.get("agents") or {}
    agent_list = agents.get("list") or []
    for agent in agent_list:
        if isinstance(agent, dict) and "name" not in agent and agent.get("id"):
            agent["name"] = _default_agent_name(agent["id"])


def _env_keys_to_remove_for_agent_id(actual_id: str, env_data: Dict[str, str]) -> List[str]:
    """根据 agent/account 占位符 ID 返回应从 env_data 中移除的 key 列表（AGENT_* 与通道相关如 DINGTALK_BOT1_*）。"""
    raw = actual_id.replace("${", "").replace("}", "").strip()
    if raw.startswith("AGENT_") and raw.endswith("_ID"):
        inner = raw[6:-3]
        segments = [f"AGENT_{inner}", inner]
        channel_map = {"DT": "DINGTALK", "FEISHU": "FEISHU", "TG": "TELEGRAM"}
        for short, long_name in channel_map.items():
            if inner.startswith(short + "_"):
                segments.append(f"{long_name}_{inner.split('_')[-1]}")
                break
        return [k for k in env_data if any(s in k for s in segments)]
    return [k for k in env_data if raw.lower() in k.lower()]


class OpenClawConfig:
    """OpenClaw 配置数据模型"""
    
    CHANNEL_TYPES = {
        "dingtalk": {"name": "钉钉", "prefix": "dt", "credentials": ["clientId", "clientSecret"]},
        "feishu": {"name": "飞书", "prefix": "feishu", "credentials": ["appId", "appSecret"]},
        "telegram": {"name": "Telegram", "prefix": "tg", "credentials": ["botToken"]}
    }
    
    def __init__(self, json_file: Optional[str] = None, env_file: Optional[str] = None):
        self.json_file = Path(json_file) if json_file else None
        self.env_file = Path(env_file) if env_file else None
        self.config_data: Dict[str, Any] = {}
        self.env_data: Dict[str, str] = {}
        self.agents: List[Dict] = []
        self.channels: Dict[str, Any] = {}
        self.bindings: List[Dict] = []
        
        if self.json_file and self.json_file.exists():
            self.load_json()
        if self.env_file and self.env_file.exists():
            self.load_env()
    
    def load_json(self):
        """加载 JSON 配置"""
        try:
            with open(self.json_file, 'r', encoding='utf-8') as f:
                self.config_data = json.load(f)
            self.agents = self.config_data.get("agents", {}).get("list", [])
            self.channels = self.config_data.get("channels", {})
            self.bindings = self.config_data.get("bindings", [])
        except (OSError, json.JSONDecodeError) as e:
            print(f"⚠️  加载 JSON 失败: {e}")
            self.config_data = self._create_default_config()
            self.agents = self.config_data["agents"]["list"]
            self.channels = self.config_data["channels"]
            self.bindings = self.config_data["bindings"]
    
    def load_env(self) -> None:
        """加载 ENV 配置（复用 _parse_env_file）"""
        if self.env_file:
            self.env_data = _parse_env_file(self.env_file)
    
    def _ensure_env_data_from_agents(self) -> None:
        """根据当前 agents 与 bindings 补全 env_data，避免从仅 JSON 加载时无 AGENT_* 键导致保存后 .env 为空。"""
        for agent in self.agents:
            aid = agent.get("id", "")
            norm = _normalize_agent_id(aid)
            ch_type = None
            for b in self.bindings:
                if _normalize_agent_id(b.get("agentId", "")) == norm:
                    ch_type = b.get("match", {}).get("channel")
                    break
            if not ch_type or ch_type not in self.CHANNEL_TYPES:
                continue
            prefix = CHANNEL_TYPE_TO_AGENT_ENV.get(ch_type, ch_type.upper())
            if "_bot" not in norm or len(norm.split("_bot")) != 2:
                continue
            try:
                bot_num = int(norm.split("_bot")[1])
            except ValueError:
                continue
            key_id = f"AGENT_{prefix}_BOT{bot_num}_ID"
            key_name = f"AGENT_{prefix}_BOT{bot_num}_NAME"
            if key_id not in self.env_data:
                self.env_data[key_id] = norm
            if key_name not in self.env_data:
                self.env_data[key_name] = agent.get("name") or f"{self.CHANNEL_TYPES[ch_type]['name']}助手{bot_num}"
            # 钉钉/飞书账号 ID 使用 AGENT_*_BOT*_ID，与 JSON 占位符一致
    
    def _load_env_current(self) -> Dict[str, str]:
        """从 .env.current 文件加载环境变量，供生成 .env.example 时复用"""
        return _parse_env_file(Path.cwd() / ".env.current")
    
    def _create_default_config(self) -> Dict:
        """创建默认配置"""
        return {
            "models": {
                "mode": "merge",
                "providers": {
                    "deepseek": {
                        "baseUrl": "https://api.deepseek.com/v1",
                        "apiKey": "${DEEPSEEK_API_KEY}",
                        "api": "openai-completions",
                        "models": [
                            {"id": "deepseek-chat", "name": "DeepSeek Chat", "contextWindow": 200000, "maxTokens": 8192},
                            {"id": "deepseek-reasoner", "name": "DeepSeek Reasoner", "contextWindow": 200000, "maxTokens": 8192}
                        ]
                    },
                    "dashscope": {
                        "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                        "apiKey": "${DASHSCOPE_API_KEY}",
                        "api": "openai-completions",
                        "models": [
                            {"id": "qwen3-max-2026-01-23", "name": "Qwen3 Max", "contextWindow": 200000, "maxTokens": 8192}
                        ]
                    },
                    "hunyuan": {
                        "baseUrl": "https://api.hunyuan.cloud.tencent.com/v1",
                        "apiKey": "${HUNYUAN_API_KEY}",
                        "api": "openai-completions",
                        "models": [
                            {"id": "hunyuan-turbos-latest", "name": "混元 TurboS Latest", "contextWindow": 200000, "maxTokens": 8192},
                            {"id": "hunyuan-t1-latest", "name": "混元 T1 Latest", "contextWindow": 200000, "maxTokens": 8192}
                        ]
                    },
                    "siliconflow": {
                        "baseUrl": "https://api.siliconflow.com/v1",
                        "apiKey": "${SILICONFLOW_API_KEY}",
                        "api": "openai-completions",
                        "models": [
                            {"id": "siliconflow-model", "name": "SiliconFlow Model", "contextWindow": 200000, "maxTokens": 8192}
                        ]
                    },
                    "zhipu": {
                        "baseUrl": "https://open.bigmodel.cn/api/paas/v4",
                        "apiKey": "${ZHIPU_API_KEY}",
                        "api": "openai-completions",
                        "models": [
                            {"id": "glm-4-flash", "name": "GLM-4 Flash", "contextWindow": 200000, "maxTokens": 8192}
                        ]
                    },
                    "ollama": {
                        "baseUrl": "http://127.0.0.1:11434/v1",
                        "apiKey": "ollama-local",
                        "api": "openai-completions",
                        "models": [
                            {"id": "qwen2.5:7b", "name": "Qwen2.5 7B", "contextWindow": 200000, "maxTokens": 8192},
                            {"id": "nomic-embed-text:latest", "name": "Nomic Embed", "contextWindow": 200000, "maxTokens": 8192}
                        ]
                    },
                    "cursor-local": {
                        "baseUrl": "http://127.0.0.1:18790/v1",
                        "apiKey": "${CURSOR_API_KEY}",
                        "api": "openai-completions",
                        "models": [
                            {"id": "auto", "name": "Auto", "contextWindow": 200000, "maxTokens": 8192},
                            {"id": "composer-1.5", "name": "Composer 1.5", "contextWindow": 200000, "maxTokens": 8192}
                        ]
                    }
                }
            },
            "agents": {"list": []},
            "bindings": [],
            "channels": {},
            "gateway": {
                "port": 18789,
                "mode": "local",
                "bind": "loopback",
                "auth": {"mode": "token", "token": "${OPENCLAW_GATEWAY_TOKEN}"}
            },
            "commands": {"restart": True},
            "tools": {
                "web": {"search": {"enabled": True}},
                "agentToAgent": {"enabled": True, "allow": []},
                "sessions": {"visibility": "all"}
            }
        }
    
    def _backup_file(self, file_path: Path) -> bool:
        """备份文件，添加时间戳。成功或无需备份返回 True。"""
        if not file_path.exists():
            return True
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_name = f"{file_path.stem}.{timestamp}{file_path.suffix}.bak"
        backup_path = file_path.parent / backup_name
        try:
            shutil.copy2(file_path, backup_path)
            print(f"  💾 已备份: {backup_path.name}")
            return True
        except OSError as e:
            print(f"  ⚠️  备份失败: {e}")
            return False
    
    def _sort_agents_and_bindings_by_channel_order(self) -> None:
        """将 agents、bindings 按通道顺序（钉钉→飞书→Telegram）及通道内 bot 编号排序，与 channels 一致。"""
        self.agents.sort(key=lambda a: _agent_sort_key_by_channel(_normalize_agent_id(a.get("id", ""))))
        self.bindings.sort(key=lambda b: _agent_sort_key_by_channel(_normalize_agent_id(b.get("agentId", ""))))

    def save(self, json_path: Optional[str] = None, env_path: Optional[str] = None):
        """保存配置（自动备份已有文件）"""
        # agents、bindings 按通道顺序排序后再写入
        self._sort_agents_and_bindings_by_channel_order()
        # 更新完整配置；channels 按 CHANNEL_ORDER 顺序写出
        self.config_data["agents"]["list"] = self.agents
        ordered_channels = {k: self.channels[k] for k in CHANNEL_KEYS if k in self.channels}
        for k in self.channels:
            if k not in ordered_channels:
                ordered_channels[k] = self.channels[k]
        self.config_data["channels"] = ordered_channels
        self.config_data["bindings"] = self.bindings
        
        # 更新 agentToAgent allow 列表（兼容旧配置缺少 tools 结构）
        self.config_data.setdefault("tools", {}).setdefault("agentToAgent", {"enabled": True, "allow": []})
        self.config_data["tools"]["agentToAgent"]["allow"] = [a["id"] for a in self.agents]
        
        # 确保每个 account、每个 agent 都有 name 字段（与对方一致）
        _ensure_account_names(self.config_data)
        _ensure_agent_names(self.config_data)
        # models.providers 按固定顺序展示
        _reorder_models_providers(self.config_data)
        
        # 保存 JSON（先备份）
        json_file = Path(json_path) if json_path else self.json_file
        if json_file:
            # 若为 example 文件，统一改为 .env.example 占位符（${VAR}），便于 apply 时从 .env.example 替换
            if "example" in str(json_file):
                _convert_config_to_example_placeholders(self.config_data)
            self._backup_file(json_file)
            with open(json_file, 'w', encoding='utf-8') as f:
                json.dump(self.config_data, f, ensure_ascii=False, indent=2)
            print(f"✓ 已保存: {json_file}")
        
        # 保存 ENV
        env_file = Path(env_path) if env_path else self.env_file
        if env_file:
            # 先根据当前 agents/bindings 补全 env_data，避免仅从 JSON 加载时无 AGENT_* 导致写出空段
            self._ensure_env_data_from_agents()
            # 加载 .env.current 中的现有值，供复用
            env_current = self._load_env_current()
            
            def get_env_value(key, default):
                """获取环境变量值，优先使用 .env.current 中的值；空值时返回 default 占位符"""
                if key in env_current:
                    v = (env_current.get(key) or "").strip()
                    if v:
                        return env_current[key]
                if key in self.env_data:
                    v = (self.env_data.get(key) or "").strip()
                    if v:
                        return self.env_data[key]
                return default
            
            lines = [
                "# OpenClaw 环境变量配置",
                f"# 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                "# 复制为 .env 后填入真实值，勿将 .env 提交到仓库",
                ""
            ]
            
            # ========== 模型 API ==========
            api_defaults = {
                "DEEPSEEK_API_KEY": "sk-你的DeepSeek密钥",
                "DASHSCOPE_API_KEY": "sk-你的DashScope密钥",
                "HUNYUAN_API_KEY": "sk-你的混元密钥",
                "SILICONFLOW_API_KEY": "sk-你的SiliconFlow密钥",
                "ZHIPU_API_KEY": "sk-你的智谱密钥",
                "OLLAMA_API_KEY": "ollama-local",
                "CURSOR_API_KEY": "local",
            }
            lines.append("# ========== 模型 API ==========")
            for k, d in api_defaults.items():
                lines.append(f"{k}={get_env_value(k, d)}")
            lines.append("")
            
            # ========== Agent ID 配置（按通道分组）==========
            lines.append("# ========== Agent ID 配置 ==========")
            
            for prefix, ch_name, _env_prefix in CHANNEL_ORDER:
                # 获取该通道的所有 agents（仅 AGENT_*_BOT*_ID 键）
                agent_keys = [k for k in self.env_data.keys() if k.startswith(f"AGENT_{prefix.upper()}_BOT") and k.endswith("_ID") and "ACCOUNT" not in k]
                if not agent_keys:
                    continue
                
                # 按 bot 编号排序
                agent_keys.sort(key=_get_bot_num_from_key)
                
                # 输出通道标题
                lines.append(f"# {ch_name}")
                
                for key in agent_keys:
                    bot_num = _get_bot_num_from_key(key)
                    agent_id = get_env_value(key, '')
                    
                    # Agent 基本信息（AGENT_*_ID 供 apply 解析 channels.accounts 的键用）
                    lines.append(f"AGENT_{prefix.upper()}_BOT{bot_num}_ID={agent_id}")
                    name_key = f"AGENT_{prefix.upper()}_BOT{bot_num}_NAME"
                    name_val = get_env_value(name_key, f"{ch_name}助手{bot_num}")
                    # 若为自引用占位符 ${AGENT_XX_BOTn_NAME} 则改为默认显示名（如 钉钉助手1）
                    if name_val.strip().startswith("${") and name_val.strip().endswith("}") and name_key in name_val:
                        name_val = f"{ch_name}助手{bot_num}"
                    lines.append(f"AGENT_{prefix.upper()}_BOT{bot_num}_NAME={name_val}")
                    if prefix == "dt":
                        lines.append(f"DINGTALK_BOT{bot_num}_APPKEY={get_env_value(f'DINGTALK_BOT{bot_num}_APPKEY', f'你的{ch_name}助手{bot_num}应用AppKey')}")
                        lines.append(f"DINGTALK_BOT{bot_num}_SECRET={get_env_value(f'DINGTALK_BOT{bot_num}_SECRET', f'你的{ch_name}助手{bot_num}应用AppSecret')}")
                    elif prefix == "feishu":
                        lines.append(f"FEISHU_BOT{bot_num}_APPID={get_env_value(f'FEISHU_BOT{bot_num}_APPID', f'cli_xxx{bot_num}')}")
                        lines.append(f"FEISHU_BOT{bot_num}_SECRET={get_env_value(f'FEISHU_BOT{bot_num}_SECRET', f'你的{ch_name}助手{bot_num}应用Secret')}")
                    elif prefix == "tg":
                        lines.append(f"TELEGRAM_BOT{bot_num}_TOKEN={get_env_value(f'TELEGRAM_BOT{bot_num}_TOKEN', f'123456:ABC-xxx{bot_num}')}")
                    
                    lines.append("")  # 空行分隔
            
            # ========== 网关鉴权 ==========
            lines.extend([
                "# ========== 网关鉴权 ==========",
                f"OPENCLAW_GATEWAY_TOKEN={get_env_value('OPENCLAW_GATEWAY_TOKEN', '请填写网关鉴权 token')}",
                ""
            ])
            
            self._backup_file(env_file)
            with open(env_file, 'w', encoding='utf-8') as f:
                f.write('\n'.join(lines))
            print(f"✓ 已保存: {env_file}")


class OpenClawManager:
    """OpenClaw 配置管理器"""
    
    def __init__(self) -> None:
        self.config: Optional[OpenClawConfig] = None
    
    def init_config(self, json_file: str = "openclaw.json", env_file: str = ".env", load_existing: bool = True):
        """初始化配置
        
        Args:
            json_file: 输出的 JSON 文件路径
            env_file: 输出的 ENV 文件路径
            load_existing: 是否尝试从现有 openclaw.json 读取环境变量值
        """
        self.config = OpenClawConfig()
        self.config.json_file = Path(json_file)
        self.config.env_file = Path(env_file)
        # 初始化默认配置结构
        self.config.config_data = self.config._create_default_config()
        self.config.agents = self.config.config_data["agents"]["list"]
        self.config.channels = self.config.config_data["channels"]
        self.config.bindings = self.config.config_data["bindings"]
        
        # 尝试从现有配置读取环境变量值（使用传入的 json_file/env_file 路径）
        if load_existing:
            existing_json = self.config.json_file
            if existing_json.exists():
                extracted = _extract_env_values_from_json(existing_json)
                if extracted:
                    self.config.env_data.update(extracted)
                    print(f"✓ 从现有配置提取 {len(extracted)} 个环境变量值")
            
            existing_env = self.config.env_file
            if existing_env.exists():
                env_vars = _parse_env_file(existing_env)
                if env_vars:
                    self.config.env_data.update(env_vars)
                    print(f"✓ 从现有 .env 提取 {len(env_vars)} 个环境变量")
        
        print(f"✓ 初始化新配置")
        return self.config
    
    def load_config(self, json_file: str = "openclaw.json", env_file: str = ".env"):
        """加载现有配置"""
        self.config = OpenClawConfig(json_file, env_file)
        print(f"✓ 已加载配置: {len(self.config.agents)} agents, {len(self.config.channels)} channels")
        return self.config
    
    # ========== CREATE ==========
    def create_channel(self, channel_type: str, bot_count: int = 1, existing_bot_nums_override: Optional[Set[int]] = None):
        """创建通道。bot_count 表示本次要新添加的机器人个数（非目标总数）；同时添加 agent 与 bindings。
        existing_bot_nums_override: 若传入（如从已应用的 openclaw.json 读取），会与 example 中的 bindings 合并统计已有 bot 编号，新 bot 从最大编号+1 起。"""
        if channel_type not in self.config.CHANNEL_TYPES:
            print(f"❌ 未知通道类型: {channel_type}")
            return False
        
        info = self.config.CHANNEL_TYPES[channel_type]
        prefix = info["prefix"]
        
        # 创建通道配置
        if channel_type not in self.config.channels:
            self.config.channels[channel_type] = {
                "enabled": True,
                "dmPolicy": "open",
                "groupPolicy": "open",
                "allowFrom": ["*"],
                "accounts": {}
            }
        
        # 统计该通道已有 bot 编号（只计在 agents 中存在的，避免孤立 binding 导致漏建 BOT1）
        valid_norms = self._agent_norm_ids_set()
        existing_bot_nums = set(existing_bot_nums_override) if existing_bot_nums_override else set()
        for b in self.config.bindings:
            if b.get("match", {}).get("channel") != channel_type:
                continue
            aid = b.get("agentId") or ""
            norm = _normalize_agent_id(aid)
            if norm not in valid_norms:
                continue
            if norm.startswith(f"{prefix}_bot") and len(norm.split("_bot")) == 2:
                try:
                    existing_bot_nums.add(int(norm.split("_bot")[1]))
                except ValueError:
                    pass
        to_add = max(0, bot_count)
        start_num = max(existing_bot_nums) + 1 if existing_bot_nums else 1
        
        for i in range(start_num, start_num + to_add):
            agent_id = f"{prefix}_bot{i}"
            
            # 创建 Agent（name 使用环境变量，与 account 一致）
            agent = {
                "id": f"${{AGENT_{agent_id.upper()}_ID}}",
                "name": f"${{AGENT_{agent_id.upper()}_NAME}}",
                "workspace": (Path.home() / ".openclaw" / f"workspace-${{AGENT_{agent_id.upper()}_ID}}").as_posix(),
                "model": {
                    "primary": "ollama/qwen2.5:7b" if i == start_num else "deepseek/deepseek-reasoner",
                    "fallbacks": ["deepseek/deepseek-chat", "dashscope/qwen3-max-2026-01-23"]
                }
            }
            self.config.agents.append(agent)
            
            # 创建绑定
            account_id = f"${{AGENT_{agent_id.upper()}_ID}}"
            
            binding = {
                "agentId": f"${{AGENT_{agent_id.upper()}_ID}}",
                "match": {"channel": channel_type, "accountId": account_id}
            }
            self.config.bindings.append(binding)
            
            # 创建账号配置（name 使用环境变量 AGENT_xxx_NAME，与 agent 一致）
            account_config = {"enabled": True, "name": f"${{AGENT_{agent_id.upper()}_NAME}}"}
            for cred in info["credentials"]:
                if channel_type == "telegram":
                    account_config[cred] = f"${{TELEGRAM_BOT{i}_TOKEN}}"
                else:
                    suffix = "APPKEY" if cred == "clientId" else ("APPID" if cred == "appId" else "SECRET")
                    account_config[cred] = f"${{{channel_type.upper()}_BOT{i}_{suffix}}}"
            
            self.config.channels[channel_type]["accounts"][account_id] = account_config
            
            # 添加环境变量
            self.config.env_data[f"AGENT_{agent_id.upper()}_ID"] = agent_id
            self.config.env_data[f"AGENT_{agent_id.upper()}_NAME"] = f"{info['name']}助手{i}"
            
            print(f"  ✓ 创建: {agent_id}")
        
        return True
    
    def _agent_norm_ids_set(self) -> Set[str]:
        """返回当前 agents 列表中所有 agent 的规范化 id 集合（用于排除孤立 binding）。"""
        return {_normalize_agent_id(a.get("id", "")) for a in self.config.agents}
    
    def get_channel_bot_count(self, channel_type: str) -> int:
        """返回该通道在当前配置中的 bot 数量（只统计在 agents 中存在的 binding，排除孤立 binding）。"""
        if channel_type not in self.config.CHANNEL_TYPES:
            return 0
        prefix = self.config.CHANNEL_TYPES[channel_type]["prefix"]
        valid_norms = self._agent_norm_ids_set()
        nums = set()
        for b in self.config.bindings:
            if b.get("match", {}).get("channel") != channel_type:
                continue
            aid = b.get("agentId") or ""
            norm = _normalize_agent_id(aid)
            if norm not in valid_norms:
                continue
            if norm.startswith(f"{prefix}_bot") and len(norm.split("_bot")) == 2:
                try:
                    nums.add(int(norm.split("_bot")[1]))
                except ValueError:
                    pass
        return len(nums)
    
    def sync_channel_to_count(self, channel_type: str, target_count: int, env_current_counts: Optional[Dict[str, int]] = None):
        """以目标数量为准同步该通道：配置中多于目标则删除多余，少于则继续创建。
        增删只针对当前配置（openclaw.example.json）；.env.current 仅作参考提示，不参与计算。"""
        if channel_type not in self.config.CHANNEL_TYPES:
            return
        env_current_counts = env_current_counts or {}
        current_in_config = self.get_channel_bot_count(channel_type)
        info = self.config.CHANNEL_TYPES[channel_type]
        prefix = info["prefix"]
        if current_in_config > target_count:
            # 收集该通道下 agent 的 (bot_num, agent_id)，按 bot_num 降序，只删除配置中多出的
            to_remove: List[tuple] = []
            for b in self.config.bindings:
                if b.get("match", {}).get("channel") != channel_type:
                    continue
                aid = b.get("agentId") or ""
                norm = _normalize_agent_id(aid)
                if norm.startswith(f"{prefix}_bot") and len(norm.split("_bot")) == 2:
                    try:
                        num = int(norm.split("_bot")[1])
                        to_remove.append((num, aid))
                    except ValueError:
                        pass
            to_remove.sort(key=lambda x: -x[0])
            n_delete = current_in_config - target_count
            for _, agent_id in to_remove[:n_delete]:
                short_id = _normalize_agent_id(agent_id)
                self.delete_agent(short_id)
            print(f"  ✓ {info['name']}: 已从 {current_in_config} 个同步为 {target_count} 个（删除 {n_delete} 个）")
        elif current_in_config < target_count:
            to_add = target_count - current_in_config
            valid_norms = self._agent_norm_ids_set()
            existing_nums = set()
            for b in self.config.bindings:
                if b.get("match", {}).get("channel") != channel_type:
                    continue
                aid = b.get("agentId") or ""
                norm = _normalize_agent_id(aid)
                if norm not in valid_norms:
                    continue
                if norm.startswith(f"{prefix}_bot") and len(norm.split("_bot")) == 2:
                    try:
                        existing_nums.add(int(norm.split("_bot")[1]))
                    except ValueError:
                        pass
            self.create_channel(channel_type, to_add, existing_bot_nums_override=existing_nums or None)
            env_hint = f"（.env.current 中有 {env_current_counts.get(channel_type, 0)} 个）" if env_current_counts.get(channel_type) else ""
            print(f"  ✓ {info['name']}: 已从 {current_in_config} 个同步为 {target_count} 个（新增 {to_add} 个）{env_hint}")
        else:
            print(f"  ✓ {info['name']}: 已是 {target_count} 个，无需变更")
    
    # ========== READ ==========
    def list_all(self):
        """列出所有配置（占位符用 .env.example 中的实际值显示）"""
        env = self.config.env_data
        _r = lambda s: _resolve_display(s, env)

        print("\n" + "=" * 60)
        print("📋 当前配置概览")
        print("=" * 60)

        # Agents
        print(f"\n👤 Agents ({len(self.config.agents)}个):")
        for i, agent in enumerate(self.config.agents, 1):
            model = agent.get("model", {})
            primary = model.get("primary", "unknown")
            print(f"  {i}. {_r(agent['id'])}")
            print(f"     模型: {primary}")
            print(f"     工作区: {_r(agent['workspace'])}")

        # Channels
        print(f"\n📡 Channels ({len(self.config.channels)}个):")
        for ch_name, ch_config in self.config.channels.items():
            info = self.config.CHANNEL_TYPES.get(ch_name, {"name": ch_name})
            accounts = ch_config.get("accounts", {})
            print(f"  • {info['name']} ({ch_name})")
            print(f"    状态: {'启用' if ch_config.get('enabled') else '禁用'}")
            print(f"    账号数: {len(accounts)}")
            for acc_id in accounts:
                print(f"      - {_r(acc_id)}")

        # Bindings
        print(f"\n🔗 Bindings ({len(self.config.bindings)}个):")
        for binding in self.config.bindings:
            match = binding.get("match", {})
            aid = _r(binding["agentId"])
            acc_id = _r(match.get("accountId", ""))
            ch = match.get("channel", "")
            print(f"  • {aid} -> {ch}/{acc_id}")

        print("\n" + "=" * 60)
    
    def _find_agent(self, agent_id: str) -> Optional[Dict]:
        """查找 Agent（支持占位符 ${AGENT_DT_BOT1_ID} 或短 ID dt_bot1）"""
        want = _normalize_agent_id(agent_id)
        for agent in self.config.agents:
            if agent["id"] == agent_id:
                return agent
            if _normalize_agent_id(agent["id"]) == want:
                return agent
        return None
    
    def delete_agent(self, agent_id: str) -> bool:
        """删除指定 Agent，同时从 agents、channels.accounts、bindings、env_data 中移除。"""
        agent = self._find_agent(agent_id)
        if not agent:
            print(f"❌ 未找到 Agent: {agent_id}")
            return False
        actual_id = agent["id"]
        to_remove_accounts = [
            (b["match"]["channel"], b["match"]["accountId"])
            for b in self.config.bindings
            if b.get("agentId") == actual_id
        ]
        self.config.agents.remove(agent)
        self.config.bindings = [b for b in self.config.bindings if b["agentId"] != actual_id]
        for ch, acc_id in to_remove_accounts:
            if ch in self.config.channels and self.config.channels[ch].get("accounts"):
                self.config.channels[ch]["accounts"].pop(acc_id, None)
        for k in _env_keys_to_remove_for_agent_id(actual_id, self.config.env_data):
            self.config.env_data.pop(k, None)
        print(f"✓ 已删除 Agent: {agent_id}（已从 agents、channels、bindings 中移除）")
        return True
    
    # ========== DELETE ==========
    def delete_channel(self, channel_type: str):
        """删除整个通道"""
        if channel_type not in self.config.channels:
            print(f"❌ 未找到通道: {channel_type}")
            return False
        
        # 获取该通道的所有 agents
        channel_agents = [b["agentId"] for b in self.config.bindings 
                         if b.get("match", {}).get("channel") == channel_type]
        
        # 删除相关 agents 并清理环境变量
        for agent_id in channel_agents:
            for k in _env_keys_to_remove_for_agent_id(agent_id, self.config.env_data):
                self.config.env_data.pop(k, None)
        
        self.config.agents = [a for a in self.config.agents if a["id"] not in channel_agents]
        
        # 删除绑定
        self.config.bindings = [b for b in self.config.bindings 
                               if b.get("match", {}).get("channel") != channel_type]
        
        # 删除通道
        del self.config.channels[channel_type]
        
        print(f"✓ 已删除通道: {channel_type} 及关联的 {len(channel_agents)} 个 agents")
        return True


def _ensure_example_files(cwd: Path) -> Tuple[Path, Path]:
    """确保 openclaw.example.json 与 .env.example 存在，否则打印并退出。返回 (example_json, example_env)。"""
    example_json = cwd / "openclaw.example.json"
    example_env = cwd / ".env.example"
    if not example_json.exists():
        print(f"❌ {example_json} 不存在，请先执行: python openclaw_cli.py create")
        sys.exit(1)
    if not example_env.exists():
        print(f"❌ {example_env} 不存在，请先执行: python openclaw_cli.py create")
        sys.exit(1)
    return example_json, example_env


def _run_apply(
    example_json: Path,
    example_env: Path,
    *,
    yes: bool = False,
    target_dir: Optional[str] = None,
) -> None:
    """执行 apply：合并示例配置并生成 openclaw.json，然后退出进程。"""
    ns = argparse.Namespace(
        example_json=str(example_json),
        example_env=str(example_env),
        target_dir=target_dir,
        yes=yes,
    )
    sys.exit(0 if cmd_apply(ns) else 1)


def interactive_create(manager: OpenClawManager):
    """交互式创建配置。以 create 数量为准：若当前（含 .env.current）多于目标则删除多余，少于则继续创建。"""
    print("\n" + "=" * 60)
    print("🚀 OpenClaw 配置向导")
    print("=" * 60)
    
    # 从 .env.current 读取各通道当前数量（若存在），用于「多了删、少了补」
    cwd = Path.cwd()
    env_current_path = cwd / ".env.current"
    env_current_counts = _bot_counts_from_env_file(env_current_path)
    if env_current_counts:
        print("\n📋 已读取 .env.current 中各通道数量，将以此与目标数量同步（多删少补）")
    
    # 选择通道
    print("\n可用通道:")
    for i, (key, info) in enumerate(manager.config.CHANNEL_TYPES.items(), 1):
        print(f"  {i}. {info['name']} ({key})")
    
    selection = input("\n选择通道 (可多选，如: 1,2,3 或 all): ").strip().lower()
    
    channels = list(manager.config.CHANNEL_TYPES.keys())
    if selection == 'all' or not selection:
        selected = channels
    else:
        try:
            indices = [int(x.strip()) for x in selection.split(',')]
            selected = [channels[i-1] for i in indices if 1 <= i <= len(channels)]
        except (ValueError, IndexError):
            print("  ⚠️  输入格式错误，默认选择全部通道")
            selected = channels
    
    # 为每个通道配置目标数量，再按目标同步（多删少补）
    for ch in selected:
        info = manager.config.CHANNEL_TYPES[ch]
        while True:
            count_str = input(f"\n{info['name']} 机器人数量 [1]: ").strip()
            if not count_str:
                count = 1
                break
            try:
                count = int(count_str)
                if count < 0:
                    count = 0  # 小于 0 按 0 处理（等效删除该通道全部）
                if count > 100:
                    print("  ⚠️  数量不能超过100，请重新输入")
                    continue
                break
            except ValueError:
                print("  ⚠️  请输入有效的数字")
        # 0 等效删除该通道全部机器人，大于 0 为目标数量
        manager.sync_channel_to_count(ch, max(0, count), env_current_counts=env_current_counts)
    
    print("\n✓ 配置创建完成！")


def main():
    parser = argparse.ArgumentParser(
        description="""OpenClaw 配置管理工具 (Windows/Linux/macOS)

7 个命令:
  env            获取当前配置 -> .env.current
  create         创建配置示例 (openclaw.example.json + .env.example)
  apply          一键应用 (example -> 无占位符 openclaw.json)
  list           列出示例配置
  add-channel    添加 N 个机器人: add-channel CHANNEL N
  delete-bot     删除指定机器人: delete-bot agent_id [可多个，逗号分隔]
  delete-channel 删除整个通道: delete-channel CHANNEL""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
用法 (7 个命令):
  env                    获取当前配置，输出到 .env.current
  create                 交互式创建示例文件，用户只改 .env.example
  apply [-y]             合并 example + .env.example，生成 openclaw.json
  list                   从 openclaw.example.json 列出配置
  add-channel CHANNEL N  新添加 N 个机器人 (如: add-channel dingtalk 2)，同时添加 agents、bindings
  delete-bot ID [ID,...] 删除指定机器人 (如: delete-bot dt_bot1 或 delete-bot dt_bot1,dt_bot2)，同时删除 agents、bindings
  delete-channel CHANNEL 删除整个通道及该通道下所有 agents、bindings (如: delete-channel dingtalk)

默认: 不带参数时按顺序执行 env -> create -> apply。
统一原则: 1.env  2.create  3.改 .env.example  4.apply

示例:
  python openclaw_cli.py env
  python openclaw_cli.py create
  python openclaw_cli.py apply -y
  python openclaw_cli.py list
  python openclaw_cli.py add-channel dingtalk 2
  python openclaw_cli.py delete-bot dt_bot1
  python openclaw_cli.py delete-bot dt_bot1,dt_bot2
  python openclaw_cli.py delete-channel dingtalk
        """
    )
    
    subparsers = parser.add_subparsers(dest="command", help="命令 (任选其一)")
    
    env_parser = subparsers.add_parser("env", help="获取当前配置，输出到 .env.current")
    env_parser.add_argument("--json", help="源 JSON (默认: ~/.openclaw/openclaw.json)")
    env_parser.add_argument("--env", help="源 ENV (默认: ~/.openclaw/.env)")
    env_parser.add_argument("--out", default=".env.current", help="输出路径")
    env_parser.add_argument("-y", "--yes", action="store_true", help="自动确认")
    
    create_parser = subparsers.add_parser("create", help="创建配置示例 (openclaw.example.json + .env.example)")
    
    apply_parser = subparsers.add_parser("apply", help="一键应用: example + .env.example -> 无占位符 openclaw.json")
    apply_parser.add_argument("--example-json", default="openclaw.example.json", help="示例 JSON")
    apply_parser.add_argument("--example-env", default=".env.example", help="示例 ENV")
    apply_parser.add_argument("--target-dir", help="输出目录 (默认: ~/.openclaw/)")
    apply_parser.add_argument("-y", "--yes", action="store_true", help="自动确认")
    
    list_parser = subparsers.add_parser("list", help="列出示例配置")
    
    add_parser = subparsers.add_parser("add-channel", help="新添加 N 个机器人: add-channel CHANNEL N")
    add_parser.add_argument("channel", choices=list(CHANNEL_KEYS), help="通道: dingtalk | feishu | telegram")
    add_parser.add_argument("count", type=int, help="新添加的机器人个数 (如 2)")
    
    del_bot_parser = subparsers.add_parser("delete-bot", help="删除指定机器人: delete-bot agent_id [可多个，逗号分隔]")
    del_bot_parser.add_argument("agent_ids", help="要删除的 agent_id，多个用逗号分隔 (如 dt_bot1 或 dt_bot1,dt_bot2)")
    
    del_ch_parser = subparsers.add_parser("delete-channel", help="删除整个通道及该通道下所有 agents、bindings")
    del_ch_parser.add_argument("channel", choices=list(CHANNEL_KEYS), help="通道类型")
    
    args = parser.parse_args()
    
    manager = OpenClawManager()
    
    def _prepare_create_manager(mgr: OpenClawManager, cwd_path: Path) -> None:
        """create 前准备：若存在 .env.current 与已应用 openclaw.json，则从它们加载，实现「从 N 个同步为 M 个」。"""
        env_current = cwd_path / ".env.current"
        applied_json = cwd_path / "openclaw.json"
        if not applied_json.exists():
            applied_json = Path.home() / ".openclaw" / "openclaw.json"
        if env_current.exists() and applied_json.exists():
            mgr.load_config(str(applied_json), str(env_current))
            print("✓ 已从 openclaw.json + .env.current 加载当前配置，将按目标数量同步（多删少补）")
        else:
            mgr.init_config("openclaw.example.json", ".env.example")
    
    # 不带参数时默认按顺序执行: env -> create -> apply（env 失败仅告警，继续 create）
    if not args.command:
        print("🚀 OpenClaw 默认流程: env -> create -> apply")
        print("提示: 使用 --help 查看所有命令\n")
        env_ns = argparse.Namespace(json=None, env=None, out=".env.current", yes=False)
        if not cmd_extract_env(env_ns):
            print("  ⚠️  env 未成功（可能无 ~/.openclaw 配置），继续执行 create 生成示例文件")
        print("\n")
        _prepare_create_manager(manager, Path.cwd())
        interactive_create(manager)
        manager.config.save("openclaw.example.json", ".env.example")
        print("\n" + "=" * 60)
        print("🎉 示例文件已生成")
        print("=" * 60)
        print("\n下一步: 编辑 .env.example 填入实际信息后，将执行 apply。")
        print("=" * 60 + "\n")
        apply_ns = argparse.Namespace(
            example_json="openclaw.example.json",
            example_env=".env.example",
            target_dir=None,
            yes=False
        )
        sys.exit(0 if cmd_apply(apply_ns) else 1)

    if args.command == "create":
        _prepare_create_manager(manager, Path.cwd())
        interactive_create(manager)
        manager.config.save("openclaw.example.json", ".env.example")
        print("\n" + "=" * 60)
        print("🎉 示例文件已生成")
        print("=" * 60)
        print("\n下一步:")
        print("  1. 编辑 .env.example 文件，填入真实的 API Key")
        print("  2. 运行: python openclaw_cli.py apply，应用到正式环境")
        print("=" * 60)
        sys.exit(0)

    elif args.command == "apply":
        sys.exit(0 if cmd_apply(args) else 1)

    elif args.command == "env":
        sys.exit(0 if cmd_extract_env(args) else 1)

    elif args.command == "add-channel":
        cwd = Path.cwd()
        example_json, example_env = _ensure_example_files(cwd)
        if args.count < 1:
            print("❌ 添加数量须为正整数")
            sys.exit(1)
        print("步骤 1/3: 执行 env，提取配置到 .env.current …")
        if not cmd_extract_env(argparse.Namespace(json=None, env=None, out=str(cwd / ".env.current"), yes=True)):
            print("  ⚠️  env 未成功（可能无 ~/.openclaw 配置），继续基于示例文件")
        print("")
        print("步骤 2/3: 根据 .env.current 同步 example，并添加 N 个机器人 …")
        manager.load_config(str(example_json), str(example_env))
        if _sync_example_from_env_current(manager, cwd, example_json, example_env):
            print("✓ 已根据 .env.current 同步 example")
        applied_json = cwd / "openclaw.json" if (cwd / "openclaw.json").exists() else Path.home() / ".openclaw" / "openclaw.json"
        existing_from_applied = _existing_bot_nums_from_json(applied_json, args.channel)
        if existing_from_applied:
            print(f"✓ 已从当前配置读取该通道已有 bot 编号: {sorted(existing_from_applied)}")
        manager.create_channel(args.channel, args.count, existing_bot_nums_override=existing_from_applied or None)
        manager.config.save(str(example_json), str(example_env))
        print(f"✓ 已更新 {example_json.name}、{example_env.name}\n")
        print("步骤 3/3: 执行 apply …")
        _run_apply(example_json, example_env, yes=False)

    elif args.command == "delete-bot":
        cwd = Path.cwd()
        example_json, example_env = _ensure_example_files(cwd)
        print("步骤 1/3: 执行 env，提取配置到 .env.current …")
        if not cmd_extract_env(argparse.Namespace(json=None, env=None, out=str(cwd / ".env.current"), yes=True)):
            print("  ⚠️  env 未成功，继续基于示例文件删除机器人")
        print("")
        print("步骤 2/3: 根据 .env.current 同步 example，并删除指定机器人 …")
        manager.load_config(str(example_json), str(example_env))
        if _sync_example_from_env_current(manager, cwd, example_json, example_env):
            print("✓ 已根据 .env.current 同步 example")
        ids = [x.strip() for x in args.agent_ids.split(",") if x.strip()]
        if not ids:
            print("❌ 请至少指定一个 agent_id")
            sys.exit(1)
        deleted = sum(1 for aid in ids if manager.delete_agent(aid))
        if deleted == 0:
            sys.exit(1)
        manager.config.save(str(example_json), str(example_env))
        print(f"✓ 已更新 {example_json.name}、{example_env.name}\n")
        print("步骤 3/3: 执行 apply …")
        _run_apply(example_json, example_env, yes=True)

    elif args.command == "list":
        cwd = Path.cwd()
        example_json, example_env = _ensure_example_files(cwd)
        manager.load_config(str(example_json), str(example_env))
        try:
            if cmd_extract_env(argparse.Namespace(json=None, env=None, out=str(cwd / ".env.current"), yes=True)) and _sync_example_from_env_current(manager, cwd, example_json, example_env):
                print("✓ 已根据 .env.current 同步 example\n")
        except Exception as e:
            print(f"  ⚠️  根据 .env.current 同步跳过: {e}\n")
        manager.list_all()
        sys.exit(0)

    elif args.command == "delete-channel":
        cwd = Path.cwd()
        example_json, example_env = _ensure_example_files(cwd)
        print("步骤 1/3: 执行 env，提取配置到 .env.current …")
        if not cmd_extract_env(argparse.Namespace(json=None, env=None, out=str(cwd / ".env.current"), yes=True)):
            print("  ⚠️  env 未成功，继续基于示例文件删除通道")
        print("")
        print("步骤 2/3: 根据 .env.current 同步 example，并删除通道 …")
        manager.load_config(str(example_json), str(example_env))
        if _sync_example_from_env_current(manager, cwd, example_json, example_env):
            print("✓ 已根据 .env.current 同步 example")
        if not manager.delete_channel(args.channel):
            sys.exit(1)
        manager.config.save(str(example_json), str(example_env))
        print(f"✓ 已更新 {example_json.name}、{example_env.name}\n")
        print("步骤 3/3: 执行 apply …")
        _run_apply(example_json, example_env, yes=True)

    sys.exit(0)


def _parse_env_file(env_path: Path) -> Dict[str, str]:
    """解析 .env 文件，返回变量字典"""
    env_vars = {}
    if not env_path.exists():
        return env_vars
    
    try:
        with open(env_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, value = line.split('=', 1)
                    env_vars[key.strip()] = _strip_env_value(value)
    except OSError as e:
        print(f"  ⚠️  解析 .env 失败: {e}")
    
    return env_vars


def _extract_env_values_from_json(json_path: Path) -> Dict[str, str]:
    """从 openclaw.json 提取环境变量值（非占位符的实际值）"""
    env_values = {}
    if not json_path.exists():
        return env_values
    
    try:
        with open(json_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        # 递归查找所有字符串值，提取非占位符的值
        def scan_value(obj, path=""):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    scan_value(v, f"{path}.{k}" if path else k)
            elif isinstance(obj, list):
                for i, v in enumerate(obj):
                    scan_value(v, f"{path}[{i}]")
            elif isinstance(obj, str):
                # 检查是否是占位符格式 ${VAR_NAME}
                if obj.startswith("${") and obj.endswith("}"):
                    return  # 跳过占位符
                
                # 根据路径判断变量名（与 MODEL_PROVIDER_ORDER 对应）
                if "apiKey" in path:
                    path_lower = path.lower()
                    if "deepseek" in path_lower:
                        env_values["DEEPSEEK_API_KEY"] = obj
                    elif "dashscope" in path_lower:
                        env_values["DASHSCOPE_API_KEY"] = obj
                    elif "hunyuan" in path_lower:
                        env_values["HUNYUAN_API_KEY"] = obj
                    elif "siliconflow" in path_lower:
                        env_values["SILICONFLOW_API_KEY"] = obj
                    elif "zhipu" in path_lower:
                        env_values["ZHIPU_API_KEY"] = obj
                    elif "ollama" in path_lower:
                        env_values["OLLAMA_API_KEY"] = obj
                    elif "cursor" in path_lower:
                        env_values["CURSOR_API_KEY"] = obj
                elif "gateway" in path and "token" in path.lower():
                    env_values["OPENCLAW_GATEWAY_TOKEN"] = obj
        
        scan_value(data)
        
    except (OSError, json.JSONDecodeError) as e:
        print(f"  ⚠️  解析 JSON 失败: {e}")
    
    return env_values


def _merge_env_into_json(json_data: Any, env_vars: Dict[str, str], resolve_all: bool = False) -> Tuple[Any, Set[str]]:
    """递归将环境变量合并到 JSON 数据中，替换 ${VAR_NAME} 占位符。
    resolve_all=True 时，未在 env_vars 中的变量用空字符串替换，保证输出中不再含 ${...}。
    返回: (合并后的数据, 被替换的变量名集合)
    """
    replaced_vars = set()
    
    def replace_in_value(value):
        if isinstance(value, str):
            pattern = r'\$\{([^}]+)\}'
            
            def replace_var(match):
                var_name = match.group(1)
                if var_name in env_vars:
                    replaced_vars.add(var_name)
                    return env_vars[var_name]
                if resolve_all:
                    return ""  # 保证生成文件无占位符，缺省用空串
                return match.group(0)
            
            return re.sub(pattern, replace_var, value)
        return value
    
    def recursive_merge(data):
        if isinstance(data, dict):
            out = {}
            for k, v in data.items():
                # 键中的占位符也替换（如 channels.accounts 的 account id）
                new_key = replace_in_value(k) if isinstance(k, str) else k
                out[new_key] = recursive_merge(v)
            return out
        elif isinstance(data, list):
            return [recursive_merge(item) for item in data]
        elif isinstance(data, str):
            return replace_in_value(data)
        else:
            return data
    
    result = recursive_merge(json_data)
    return result, replaced_vars


def cmd_apply(args) -> bool:
    """一键应用示例配置：将 openclaw.example.json 与 .env.example 合并，生成 ~/.openclaw/openclaw.json（不生成 .env）"""
    example_json = Path(args.example_json)
    example_env = Path(args.example_env)
    
    if args.target_dir:
        target_dir = Path(args.target_dir)
    else:
        target_dir = Path.home() / ".openclaw"
    target_json = target_dir / "openclaw.json"
    
    print("\n" + "=" * 60)
    print("🚀 apply：合并示例配置并生成 openclaw.json")
    print("=" * 60)
    print("说明: 将 openclaw.example.json 与 .env.example 合并，输出到 ~/.openclaw/openclaw.json，不生成 .env")
    
    print("\n📋 检测示例文件:")
    
    if not example_json.exists():
        print(f"  ❌ {example_json} 不存在")
        return False
    print(f"  ✓ {example_json} ({example_json.stat().st_size} bytes)")
    try:
        with open(example_json, 'r', encoding='utf-8') as f:
            json_data = json.load(f)
        agents_count = len(json_data.get("agents", {}).get("list", []))
        channels_count = len(json_data.get("channels", {}))
        print(f"    - Agents: {agents_count} 个, Channels: {channels_count} 个")
    except (OSError, json.JSONDecodeError) as e:
        print(f"  ❌ 读取 JSON 失败: {e}")
        return False

    if not example_env.exists():
        print(f"  ❌ {example_env} 不存在（apply 需用其值替换 JSON 中的 ${{VAR}}）")
        return False
    print(f"  ✓ {example_env} ({example_env.stat().st_size} bytes)")
    env_vars = _parse_env_file(example_env)
    print(f"    - 环境变量: {len(env_vars)} 个")
    
    # 先补全 account/agent 的 name（占位符），再合并，使最终文件无任何 ${VAR}
    _ensure_account_names(json_data)
    _ensure_agent_names(json_data)
    json_merged, replaced_vars = _merge_env_into_json(json_data, env_vars, resolve_all=True)
    _reorder_models_providers(json_merged)
    print(f"\n🔀 合并: 已替换 {len(replaced_vars)} 个占位符")
    
    current_json = Path.cwd() / "openclaw.json"
    print(f"\n📁 输出:")
    print(f"  1. {target_json}")
    print(f"  2. {current_json}（当前目录）")
    if target_json.exists():
        print(f"  ⚠️  目标已存在，将覆盖")
    if current_json.exists():
        print(f"  ⚠️  当前目录 openclaw.json 已存在，将覆盖")
    
    if not args.yes:
        print("\n" + "-" * 60)
        print("提示: 如需修改配置，请先编辑 .env.example 填入实际信息，保存后再执行 apply。")
        print("-" * 60)
    if not _confirm_yes("是否写入以上配置? [Y/n]: ", skip=args.yes, prefix="" if args.yes else "\n", default_yes=True):
        print("❌ 已取消")
        return False

    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        if target_json.exists():
            backup_name = f"{target_json.stem}.{datetime.now().strftime('%Y%m%d_%H%M%S')}{target_json.suffix}.bak"
            backup_path = target_json.parent / backup_name
            shutil.copy2(target_json, backup_path)
            print(f"\n💾 已备份: {backup_path.name}")
        with open(target_json, 'w', encoding='utf-8') as f:
            json.dump(json_merged, f, ensure_ascii=False, indent=2)
        print(f"✓ 已写入: {target_json}")
        # 当前目录也生成一份
        with open(current_json, 'w', encoding='utf-8') as f:
            json.dump(json_merged, f, ensure_ascii=False, indent=2)
        print(f"✓ 已写入: {current_json}")
    except OSError as e:
        print(f"\n❌ 写入失败: {e}")
        return False

    unused = set(env_vars.keys()) - replaced_vars
    if unused:
        print(f"  ⚠️  未使用的变量: {len(unused)} 个")
    
    print("\n" + "=" * 60)
    print("🎉 配置应用成功！")
    print("=" * 60)
    print(f"\n已生成: {target_json}、当前目录 openclaw.json")
    print(f"下一步: 运行 openclaw gateway restart 使配置生效")
    print("=" * 60)
    return True


def _fallback_extract_agents_from_bindings(
    data: Dict[str, Any],
    env_vars: Dict[str, str],
    env_from_file: Dict[str, str],
    get_value: Any,
) -> None:
    """当主路径未从 agents 提取到变量时，仅从 bindings + channels.accounts 推断并写入 env_vars。"""
    # 按通道分组 bindings，通道内按 agentId 排序以稳定编号
    by_ch: Dict[str, List[Dict]] = {ch: [] for ch in CHANNEL_KEYS}
    for b in data.get("bindings", []):
        ch = b.get("match", {}).get("channel")
        if ch in by_ch:
            by_ch[ch].append(b)
    for ch in CHANNEL_KEYS:
        bindings_ch = by_ch.get(ch, [])
        # 按 agentId 规范化后排序，使编号稳定
        bindings_ch.sort(key=lambda b: _normalize_agent_id(b.get("agentId", "")))
        for idx, b in enumerate(bindings_ch, 1):
            bot_num = idx
            agent_id_raw = b.get("agentId", "")
            account_id_raw = b.get("match", {}).get("accountId", "")
            actual_id, _ = get_value(agent_id_raw)
            prefix = CHANNEL_TYPE_TO_AGENT_ENV.get(ch, ch.upper())
            env_vars[f"AGENT_{prefix}_BOT{bot_num}_ID"] = actual_id if isinstance(actual_id, str) else str(actual_id)
            ch_config = data.get("channels", {}).get(ch, {})
            accounts = ch_config.get("accounts", {})
            account_config = None
            for acc_id, acc_cfg in accounts.items():
                if _normalize_agent_id(acc_id) == _normalize_agent_id(account_id_raw):
                    account_config = acc_cfg
                    break
            name = (account_config or {}).get("name") or f"{ch}助手{bot_num}"
            env_vars[f"AGENT_{prefix}_BOT{bot_num}_NAME"] = name
            if ch in ("dingtalk", "feishu"):
                env_vars[f"AGENT_{prefix}_BOT{bot_num}_ID"] = actual_id if isinstance(actual_id, str) else str(actual_id)
            if not account_config:
                continue
            if ch == "dingtalk":
                v, _ = get_value(account_config.get("clientId", ""))
                env_vars[f"DINGTALK_BOT{bot_num}_APPKEY"] = v or ""
                v, _ = get_value(account_config.get("clientSecret", ""))
                env_vars[f"DINGTALK_BOT{bot_num}_SECRET"] = v or ""
            elif ch == "feishu":
                v, _ = get_value(account_config.get("appId", ""))
                env_vars[f"FEISHU_BOT{bot_num}_APPID"] = v or ""
                v, _ = get_value(account_config.get("appSecret", ""))
                env_vars[f"FEISHU_BOT{bot_num}_SECRET"] = v or ""
            elif ch == "telegram":
                v, _ = get_value(account_config.get("botToken", ""))
                env_vars[f"TELEGRAM_BOT{bot_num}_TOKEN"] = v or ""


def _extract_all_env_vars(json_path: Path, env_path: Path) -> Dict[str, str]:
    """从 JSON 和 ENV 文件中提取所有环境变量
    
    逻辑：
    1. 先加载 .env 文件到内存
    2. 解析 JSON，当遇到占位符 ${VAR_NAME} 时，从 .env 中查找对应的值
    3. 如果 .env 中没有，则保留占位符中的变量名作为值
    """
    env_vars = {}
    
    # 1. 先加载 .env 文件（供后续查找占位符使用）
    env_from_file = {}
    if env_path.exists():
        env_from_file = _parse_env_file(env_path)
    
    # 2. 从 JSON 文件提取
    if json_path.exists():
        try:
            with open(json_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            
            # 辅助函数：获取值（如果是占位符则从 .env 查找）
            def get_value(value):
                if isinstance(value, str) and value.startswith("${") and value.endswith("}"):
                    var_name = value[2:-1]  # 去掉 ${ 和 }
                    # 优先从 .env 文件查找
                    if var_name in env_from_file:
                        return env_from_file[var_name], var_name
                    # 如果 .env 中没有，返回变量名本身（小写化）
                    return var_name.lower(), var_name
                return value, None
            
            # 提取模型 API Keys
            providers = data.get("models", {}).get("providers", {})
            for provider_name, provider_config in providers.items():
                api_key = provider_config.get("apiKey", "")
                actual_value, var_name = get_value(api_key)
                if provider_name == "deepseek":
                    env_vars["DEEPSEEK_API_KEY"] = actual_value
                elif provider_name == "hunyuan":
                    env_vars["HUNYUAN_API_KEY"] = actual_value
                elif provider_name == "dashscope":
                    env_vars["DASHSCOPE_API_KEY"] = actual_value
                elif provider_name == "ollama":
                    env_vars["OLLAMA_API_KEY"] = actual_value
                elif provider_name == "cursor-local":
                    env_vars["CURSOR_API_KEY"] = actual_value
                elif provider_name == "siliconflow":
                    env_vars["SILICONFLOW_API_KEY"] = actual_value
                elif provider_name == "zhipu":
                    env_vars["ZHIPU_API_KEY"] = actual_value
            
            # 提取 Gateway Token
            gateway = data.get("gateway", {})
            token = gateway.get("auth", {}).get("token", "")
            actual_value, var_name = get_value(token)
            env_vars["OPENCLAW_GATEWAY_TOKEN"] = actual_value
            
            # 提取 Agent ID 和账号信息（兼容 agents 为数组或 agents.list）
            _agents_raw = data.get("agents")
            if isinstance(_agents_raw, list):
                agents = _agents_raw
            else:
                agents = (_agents_raw or {}).get("list", [])
            channels = data.get("channels", {})
            
            def _normalize_id_for_match(aid: str) -> str:
                """统一为可比较形式：${AGENT_DT_BOT1_ID} / AGENT_DT_BOT1_ID / dt_bot1 -> dt_bot1"""
                s = (aid or "").replace("${", "").replace("}", "").strip().lower()
                if s.endswith("_account_id"):
                    s = s[:-12] + "_id"  # agent_dt_bot1_account_id -> agent_dt_bot1_id
                if s.startswith("agent_") and s.endswith("_id"):
                    return s[6:-3]  # agent_dt_bot1_id -> dt_bot1
                return s
            
            # 按通道类型分组 agents
            channel_agents = {"dingtalk": [], "feishu": [], "telegram": []}
            
            for idx, agent in enumerate(agents):
                agent_id = agent.get("id", "")
                agent_name = agent.get("name", "")
                
                # 确定 agent 所属的通道类型
                ch_type = None
                norm_agent = _normalize_id_for_match(agent_id)
                for binding in data.get("bindings", []):
                    binding_agent_id = binding.get("agentId", "")
                    norm_binding = _normalize_id_for_match(binding_agent_id)
                    if norm_binding == norm_agent or binding_agent_id == agent_id:
                        ch_type = binding.get("match", {}).get("channel")
                        break
                
                if not ch_type:
                    # 从 agent id 推断通道类型
                    clean_id = norm_agent or agent_id.replace("${", "").replace("}", "").lower()
                    if "dt_" in clean_id or "dingtalk" in clean_id:
                        ch_type = "dingtalk"
                    elif "feishu" in clean_id:
                        ch_type = "feishu"
                    elif "tg_" in clean_id or "telegram" in clean_id:
                        ch_type = "telegram"
                    else:
                        ch_type = "feishu"  # 默认
                
                if ch_type in channel_agents:
                    bot_num = _bot_num_from_agent_id(agent_id, norm_agent)
                    if bot_num <= 0:
                        bot_num = len(channel_agents[ch_type]) + 1
                    channel_agents[ch_type].append({
                        "id": agent_id,
                        "name": agent_name,
                        "index": bot_num
                    })
            
            # 为每个通道的 agents 生成环境变量
            for ch_type, agents_list in channel_agents.items():
                prefix = CHANNEL_TYPE_TO_AGENT_ENV.get(ch_type, ch_type.upper())
                
                for agent_info in agents_list:
                    bot_num = agent_info["index"]
                    agent_id = agent_info["id"]
                    agent_name = agent_info["name"] or f"助手{bot_num}"
                    
                    # Agent ID：如果是占位符则从 .env 提取，否则使用原值
                    actual_id, id_var_name = get_value(agent_id)
                    if id_var_name:
                        # 是占位符，设置对应的变量名
                        env_vars[id_var_name] = actual_id
                        # 同时推断 NAME 变量
                        name_var = id_var_name.replace("_ID", "_NAME")
                        if name_var not in env_from_file:
                            env_vars[name_var] = agent_name
                        else:
                            env_vars[name_var] = env_from_file[name_var]
                    else:
                        # 不是占位符，生成变量名
                        env_vars[f"AGENT_{prefix}_BOT{bot_num}_ID"] = actual_id
                        env_vars[f"AGENT_{prefix}_BOT{bot_num}_NAME"] = agent_name
                    
                    # 查找对应的 channel account 配置（用统一规范化形式比较）
                    ch_config = channels.get(ch_type, {})
                    accounts = ch_config.get("accounts", {})
                    norm_agent_for_account = _normalize_id_for_match(agent_id)
                    for account_id, account_config in accounts.items():
                        norm_account = _normalize_id_for_match(account_id)
                        match = False
                        if norm_account == norm_agent_for_account:
                            match = True
                        else:
                            for binding in data.get("bindings", []):
                                nb = _normalize_id_for_match(binding.get("agentId", ""))
                                nacc = _normalize_id_for_match(binding.get("match", {}).get("accountId", ""))
                                if nb == norm_agent_for_account and nacc == norm_account:
                                    match = True
                                    break
                        
                        if match:
                            # 提取账号 ID
                            actual_account_id, account_var_name = get_value(account_id)
                            if account_var_name:
                                env_vars[account_var_name] = actual_account_id
                            else:
                                env_vars[f"AGENT_{prefix}_BOT{bot_num}_ID"] = actual_account_id
                            
                            # 提取凭证
                            if ch_type == "dingtalk":
                                client_id = account_config.get("clientId", "")
                                actual_value, var_name = get_value(client_id)
                                if var_name:
                                    env_vars[var_name] = actual_value
                                else:
                                    env_vars[f"DINGTALK_BOT{bot_num}_APPKEY"] = actual_value
                                
                                client_secret = account_config.get("clientSecret", "")
                                actual_value, var_name = get_value(client_secret)
                                if var_name:
                                    env_vars[var_name] = actual_value
                                else:
                                    env_vars[f"DINGTALK_BOT{bot_num}_SECRET"] = actual_value
                                    
                            elif ch_type == "feishu":
                                app_id = account_config.get("appId", "")
                                actual_value, var_name = get_value(app_id)
                                if var_name:
                                    env_vars[var_name] = actual_value
                                else:
                                    env_vars[f"FEISHU_BOT{bot_num}_APPID"] = actual_value
                                
                                app_secret = account_config.get("appSecret", "")
                                actual_value, var_name = get_value(app_secret)
                                if var_name:
                                    env_vars[var_name] = actual_value
                                else:
                                    env_vars[f"FEISHU_BOT{bot_num}_SECRET"] = actual_value
                                    
                            elif ch_type == "telegram":
                                bot_token = account_config.get("botToken", "")
                                actual_value, var_name = get_value(bot_token)
                                if var_name:
                                    env_vars[var_name] = actual_value
                                else:
                                    env_vars[f"TELEGRAM_BOT{bot_num}_TOKEN"] = actual_value
                            break
            
            # 若主路径未提取到任何 Agent 变量，则从 bindings + channels.accounts 推断（兼容不同 JSON 结构）
            has_agent_vars = any(k.startswith("AGENT_") and k.endswith("_ID") and "ACCOUNT" not in k for k in env_vars)
            if not has_agent_vars and data.get("bindings") and data.get("channels"):
                _fallback_extract_agents_from_bindings(data, env_vars, env_from_file, get_value)
                            
        except (OSError, json.JSONDecodeError) as e:
            print(f"  [!] 解析 JSON 失败: {e}")
    
    # 3. 最后合并 .env 文件中的其他变量（确保不遗漏）
    for key, value in env_from_file.items():
        if key not in env_vars:
            env_vars[key] = value
    
    return env_vars


def cmd_extract_env(args) -> bool:
    """从正式环境提取环境变量到 .env.current"""
    # 确定默认路径
    default_dir = Path.home() / ".openclaw"
    
    if args.json:
        json_path = Path(args.json)
    else:
        json_path = default_dir / "openclaw.json"
    
    if args.env:
        env_path = Path(args.env)
    else:
        env_path = default_dir / ".env"
    
    out_path = Path(args.out)
    
    print("\n" + "=" * 60)
    print("📤 env：从正式环境提取环境变量到 .env.current")
    print("=" * 60)
    print("说明: 从 openclaw.json 与 .env 提取变量，输出到 .env.current，便于备份或迁移。")
    
    # 检查源文件
    print("\n📋 检测源文件:")
    
    if not json_path.exists():
        print(f"  ❌ JSON 文件不存在: {json_path}")
        return False
    print(f"  ✓ JSON: {json_path} ({json_path.stat().st_size} bytes)")
    
    if env_path.exists():
        print(f"  ✓ ENV:  {env_path} ({env_path.stat().st_size} bytes)")
    else:
        print(f"  ⚠️  ENV:  {env_path} 不存在（将仅从 JSON 提取）")
    
    # 提取环境变量
    print("\n🔍 提取环境变量...")
    env_vars = _extract_all_env_vars(json_path, env_path)
    
    if not env_vars:
        print("  ⚠️  未找到任何环境变量")
        return False

    print(f"  ✓ 提取到 {len(env_vars)} 个变量")
    
    # 显示输出路径
    print(f"\n📁 输出路径: {out_path}")
    
    if out_path.exists():
        print(f"  ⚠️  警告: 输出文件已存在，将被覆盖")
    
    # 显示提取的变量摘要
    print("\n📊 变量摘要:")
    api_keys = [k for k in env_vars.keys() if "API_KEY" in k or "TOKEN" in k]
    agent_vars = [k for k in env_vars.keys() if "AGENT_" in k and "_ID" in k]
    other_vars = [k for k in env_vars.keys() if k not in api_keys and k not in agent_vars]
    
    if api_keys:
        print(f"  - API Keys / Tokens: {len(api_keys)} 个")
        for k in api_keys[:3]:  # 最多显示3个
            print(f"    - {k}")
        if len(api_keys) > 3:
            print(f"    ... 还有 {len(api_keys) - 3} 个")
    
    if agent_vars:
        print(f"  - Agent IDs: {len(agent_vars)} 个")
        for k in agent_vars[:3]:
            print(f"    - {k} = {env_vars[k]}")
        if len(agent_vars) > 3:
            print(f"    ... 还有 {len(agent_vars) - 3} 个")
    
    if other_vars:
        print(f"  - 其他变量: {len(other_vars)} 个")
    
    if not _confirm_yes("是否保存到上述输出文件? [Y/n]: ", skip=args.yes, prefix="\n" + "-" * 60, default_yes=True):
        print("❌ 已取消")
        return False

    # 生成 .env.current 内容（格式参考 .env.example）
    lines = [
        "# OpenClaw 环境变量配置 - 从正式环境提取",
        f"# 源 JSON: {json_path}",
        f"# 源 ENV: {env_path}",
        f"# 提取时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "# 复制为 .env 后填入真实值，勿将 .env 提交到仓库",
        ""
    ]
    
    # ========== 模型 API ==========
    lines.append("# ========== 模型 API ==========")
    model_api_defaults = {
        "DEEPSEEK_API_KEY": "sk-你的DeepSeek密钥",
        "DASHSCOPE_API_KEY": "sk-你的DashScope密钥",
        "HUNYUAN_API_KEY": "sk-你的混元密钥",
        "SILICONFLOW_API_KEY": "sk-你的SiliconFlow密钥",
        "ZHIPU_API_KEY": "sk-你的智谱密钥",
        "OLLAMA_API_KEY": "ollama-local",
        "CURSOR_API_KEY": "local",
    }
    for key in model_api_defaults:
        val = (env_vars.get(key) or "").strip()
        if not val:
            val = model_api_defaults[key]
        lines.append(f"{key}={val}")
    # 添加其他可能的 API keys
    for key in sorted(env_vars.keys()):
        if "API_KEY" in key and key not in model_api_defaults and "AGENT_" not in key:
            lines.append(f"{key}={env_vars[key]}")
    lines.append("")
    
    # ========== Agent ID 配置（按通道分组）==========
    lines.append("# ========== Agent ID 配置 ==========")
    
    for prefix, ch_name, _env_prefix in CHANNEL_ORDER:
        # 获取该通道的所有 agents
        agent_id_keys = [k for k in env_vars.keys() if k.startswith(f"AGENT_{prefix.upper()}_BOT") and k.endswith("_ID") and "ACCOUNT" not in k]
        if not agent_id_keys:
            continue
        
        # 按 bot 编号排序
        agent_id_keys.sort(key=_get_bot_num_from_key)
        
        # 输出通道标题（第一个 bot 前）
        lines.append(f"# {ch_name}")
        
        for key in agent_id_keys:
            bot_num = _get_bot_num_from_key(key)
            agent_id = env_vars[key]
            
            # Agent 基本信息
            lines.append(f"AGENT_{prefix.upper()}_BOT{bot_num}_ID={agent_id}")
            
            # Agent 名称：若为自引用占位符则写默认显示名（如 钉钉助手1）
            name_key = f"AGENT_{prefix.upper()}_BOT{bot_num}_NAME"
            name_val = env_vars.get(name_key) or f"{ch_name}助手{bot_num}"
            if name_val.strip().startswith("${") and name_val.strip().endswith("}") and name_key in name_val:
                name_val = f"{ch_name}助手{bot_num}"
            lines.append(f"AGENT_{prefix.upper()}_BOT{bot_num}_NAME={name_val}")
            # 通道特定凭证（与 .env.example 结构一致，缺则写占位符）
            if prefix == "dt":
                appkey_key = f"DINGTALK_BOT{bot_num}_APPKEY"
                secret_key = f"DINGTALK_BOT{bot_num}_SECRET"
                lines.append(f"{appkey_key}={env_vars.get(appkey_key) or f'你的{ch_name}助手{bot_num}应用AppKey'}")
                lines.append(f"{secret_key}={env_vars.get(secret_key) or f'你的{ch_name}助手{bot_num}应用AppSecret'}")
            elif prefix == "feishu":
                appid_key = f"FEISHU_BOT{bot_num}_APPID"
                secret_key = f"FEISHU_BOT{bot_num}_SECRET"
                lines.append(f"{appid_key}={env_vars.get(appid_key) or f'cli_xxx{bot_num}'}")
                lines.append(f"{secret_key}={env_vars.get(secret_key) or f'你的{ch_name}助手{bot_num}应用Secret'}")
            elif prefix == "tg":
                token_key = f"TELEGRAM_BOT{bot_num}_TOKEN"
                lines.append(f"{token_key}={env_vars.get(token_key) or f'123456:ABC-xxx{bot_num}'}")
            lines.append("")  # 空行分隔
    
    # ========== 网关鉴权 ==========
    lines.append("# ========== 网关鉴权 ==========")
    gw_token = (env_vars.get("OPENCLAW_GATEWAY_TOKEN") or "").strip()
    if not gw_token:
        gw_token = "请填写网关鉴权 token"
    lines.append(f"OPENCLAW_GATEWAY_TOKEN={gw_token}")
    # 添加其他网关相关变量
    for key in sorted(env_vars.keys()):
        if "GATEWAY" in key and key != "OPENCLAW_GATEWAY_TOKEN":
            lines.append(f"{key}={env_vars[key]}")
    lines.append("")
    
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines))
        print(f"\n✓ 已保存: {out_path}")
        print(f"  共 {len(env_vars)} 个变量")
    except OSError as e:
        print(f"\n❌ 保存失败: {e}")
        return False

    # 完成提示
    print("\n" + "=" * 60)
    print("🎉 env 完成！")
    print("=" * 60)
    print(f"\n结果: 输出文件 {out_path}，共 {len(env_vars)} 个变量")
    print(f"\n💡 提示:")
    print("  • 此文件包含敏感信息，请妥善保管")
    print("  • 可用于备份或迁移到其他环境")
    print("  • 如需恢复，可复制到 ~/.openclaw/.env")
    print("=" * 60)
    return True


if __name__ == "__main__":
    main()
