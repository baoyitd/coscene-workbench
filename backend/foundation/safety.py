"""错误信息的安全处理：凭据脱敏与截断标记（第一轮整改 F08）。

留痕与展示规则：
- 定位所需的运行、动作、目标及安全失败信息照常保留；
- 疑似口令、令牌、密钥及带凭据的连接串一律替换为 `【已脱敏:<类别>】`；
- 任何截取或遮蔽都追加明确标记（`…[已截断]` / `本消息含 N 处已脱敏内容`）；
- 不承诺识别任意自由文本中的所有秘密；处理边界见各正则。无法安全判断的
  异常内容使用限长摘要（见 instance 的失败处理与 safe_error_detail）。

使用合成标记测试，不使用真实凭据。
"""

from __future__ import annotations

import re
from typing import Any

TRUNCATION_MARK = "…[已截断]"

# 键名=值 / 键名: 值 形式的敏感字段（口令、令牌、密钥等）。
# 值支持引号包裹（可含空格）或裸串（R2-05：password="first x last" 须整体遮蔽）。
_KV = re.compile(
    r"(?i)([\"']?[\w.-]*(?:passw(?:or)?d|secret|token|api[-_]?key|access[-_]?key|"
    r"private[-_]?key|credential[s]?|auth)[\"']?\s*[=:]\s*)"
    r"(\"[^\"]*\"|'[^']*'|\S+)")
# URL 内嵌 basic auth 凭据
_URL_USERINFO = re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s@/]+@")
# Bearer/Basic 认证值
_AUTH_HEADER = re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
# 常见令牌格式（长随机串前带类型词）
_TOKEN_WORD = re.compile(r"(?i)\b(?:sk|ghp|gho|xoxb|akia)[-_][A-Za-z0-9]{8,}\b")
# DSN 中含密码参数
_DSN_PASSWORD = re.compile(r"(?i)([?;&](?:password|pass|pwd)=)[^&;\s\"']+")


def redact_secrets(text: str) -> tuple[str, int]:
    """把疑似凭据替换为带类别的占位符，返回结果与遮蔽次数。"""
    count = 0

    def _sub(pattern: re.Pattern, category: str, value: str) -> str:
        nonlocal count
        replaced, hits = pattern.subn(f"【已脱敏:{category}】", value)
        count += hits
        return replaced

    value = str(text)
    for pattern, category in (
            (_URL_USERINFO, "连接串凭据"), (_KV, "凭据字段"),
            (_AUTH_HEADER, "认证头"), (_TOKEN_WORD, "令牌"),
            (_DSN_PASSWORD, "连接串参数")):
        value = _sub(pattern, category, value)
    return value, count


def safe_error_text(text: str, limit: int = 500) -> str:
    """把任意错误文本转为可展示/留痕的安全形式：脱敏 + 限长 + 显式标记。

    截取或遮蔽都有明确标识，不静默丢弃内容。
    """
    body, masked = redact_secrets(text)
    if len(body) > limit:
        body = body[:limit] + TRUNCATION_MARK
    if masked:
        body += f"（本消息含 {masked} 处已脱敏内容）"
    return body


def safe_error_detail(exc: BaseException, limit: int = 400) -> str:
    """把异常转为安全摘要：取异常消息，异常消息为空时降级为类型名。"""
    raw = str(exc) if isinstance(exc, BaseException) else ""
    body = raw.strip() or type(exc).__name__
    return safe_error_text(body, limit)


# 遮蔽占位符前缀（redact_secrets 生成），用于统计一行内的已脱敏处数。
_MASK_PREFIX = "【已脱敏:"


def safe_error_brief(text: str, limit: int = 200) -> str:
    """CF-WO-012 R1（F01）：先对**完整**文本脱敏，再取首行并限长截断。

    与"先截断后脱敏"的旧实现的区别：较长的带引号值（如 password="多词…"）
    若闭合引号落在截断边界之外，先截断会使脱敏正则无法识别完整值，凭据片段
    逃逸进入诊断/留痕。这里先对整段内容执行 redact_secrets（跨行引号值同样
    完整识别），再取首行做限长截取；截断与脱敏都保留明确标记（同
    safe_error_text 规则）。不承诺识别任意自由文本中的所有秘密。
    """
    body, _ = redact_secrets(str(text).strip())
    line = body.split("\n")[0]
    masked = line.count(_MASK_PREFIX)
    if len(line) > limit:
        line = line[:limit] + TRUNCATION_MARK
    if masked:
        line += f"（本消息含 {masked} 处已脱敏内容）"
    return line


def sanitize_value(value: Any, limit: int = 300, _depth: int = 0) -> Any:
    """R3-05：结构化载荷的安全副本（运行步骤 input/output、审计嵌套载荷）。

    - 字典按字段名识别已知敏感项（password、api_key、access_token、credentials
      等及大小写/分隔符变化），整体遮蔽其值，嵌套字典与列表同样处理；
    - 其余字符串按脱敏规则处理并限长（带截断标记），数字/布尔/None 原样保留；
    - 过深层级以类型摘要代替。功能态数据（页面快照、用户自己的草稿与消息）
      不在此处重写——本函数用于遥测与留痕副本。
    """
    if _depth > 6:
        return f"<{type(value).__name__}>"
    if isinstance(value, str):
        return safe_error_text(value, limit)
    if isinstance(value, dict):
        sanitized = {}
        for key, item in value.items():
            if _sensitive_key(str(key)):
                sanitized[str(key)] = "【已脱敏:敏感字段】"
            else:
                sanitized[str(key)] = sanitize_value(item, limit, _depth + 1)
        return sanitized
    if isinstance(value, (list, tuple)):
        return [sanitize_value(item, limit, _depth + 1) for item in value]
    return value


# 已知敏感字段名（按键的组成词判断，避免误伤 author 等普通词）。
# 组成词同时按分隔符与驼峰边界切分：userPassword→user/password、
# clientSecret→client/secret 等带前缀的常见凭据名称同样命中（R4-05/L04）。
_SENSITIVE_KEY_PARTS = {
    "password", "passwd", "pwd", "secret", "token", "apikey", "credential",
    "credentials", "auth",
}
# 大写/连写变体（如 USERPASSWORD、CLIENTSECRET）无法按组成词切分时，
# 以"以已知敏感词结尾"的保守规则识别（R5-06）；author 等普通词不匹配。
_SENSITIVE_KEY_SUFFIXES = ("password", "passwd", "secret", "apikey", "accesskey",
                           "privatekey", "accesstoken", "refreshtoken",
                           "credential", "credentials")
_SENSITIVE_KEY_JOINED = ("apikey", "accesskey", "privatekey", "accesstoken", "refreshtoken")


def _sensitive_key(key: str) -> bool:
    # 驼峰边界插入分隔符后再按非字母数字切分：userPassword → user, password
    camel_split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key)
    parts = [part for part in re.split(r"[^a-z0-9]+", camel_split.lower()) if part]
    if any(part in _SENSITIVE_KEY_PARTS for part in parts):
        return True
    joined = "".join(parts)
    return (any(word in joined for word in _SENSITIVE_KEY_JOINED)
            or any(joined.endswith(suffix) for suffix in _SENSITIVE_KEY_SUFFIXES))
