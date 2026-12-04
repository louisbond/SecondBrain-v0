"""SecondBrain 配置加载。

配置来源优先级（后者覆盖前者）：
1. 内置默认值（本模块 DEFAULTS）
2. config.toml（项目 config/ 或用户目录 ~/.secondbrain/config.toml）
3. secrets.json（0600，存放 token / cookie 等敏感项）
4. 环境变量 SECOND_BRAIN_*（用于打包发行版覆盖）

设计要点：
- md 文件是唯一真相源，SQLite 只是可重建的索引，因此本模块只管"路径与开关"，
  不缓存任何知识内容。
- 所有路径统一解析为绝对路径，Windows 路径不做 POSIX 化，避免反斜杠转义问题。
"""

from __future__ import annotations

import json
import logging
import math
import os
import sys
import tempfile
import threading
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from app.core.asr_models import normalize_model_id

APP_NAME = "SecondBrain"

# **全应用唯一版本源**（v39）。
#
# 以前版本号散在三处硬编码（FastAPI app、/api/health、/diagnose），
# 而这里的 APP_VERSION 根本没人用 —— 于是侧边栏显示的版本号
# 和真实进度永远对不上（都写到 v38 了还写着 0.5.0）。
# 现在：改这一行，后端接口 / 前端显示 / 打包元数据一起变。
APP_VERSION = "0.11.6"


def _detect_project_root() -> Path:
    """项目根目录。

    开发态：backend/app/core/config.py -> backend/app/core -> backend/app -> backend -> <root>
    打包态（PyInstaller）：exe 同级目录 —— 配置、数据、vault 引用都落在那里，
    不能指向 _MEIPASS（那是每次启动都会解包的临时目录）。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


PROJECT_ROOT = _detect_project_root()

_cfg_logger = logging.getLogger("sb.config")


def _bundled_config_template() -> Path | None:
    """包内配置模板（首次运行时复制到 exe 同级，用户可自行修改）。"""
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    roots.append(PROJECT_ROOT)
    for root in roots:
        candidate = root / "config" / "config.example.toml"
        if candidate.exists():
            return candidate
    return None


def _resolve_bin_dir(toml_data: dict[str, Any]) -> Path:
    """内嵌二进制目录（yt-dlp / ffmpeg）。

    打包态：优先用包内 `_MEIPASS/bin`（随 exe 走），
    用户在 config.toml 里显式写了 storage.bin_dir 时以用户为准。
    """
    explicit = _get(toml_data, "storage.bin_dir", "")
    if explicit:
        p = Path(str(explicit)).expanduser()
        return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        packaged = Path(meipass) / "bin"
        if packaged.is_dir():
            return packaged
    return PROJECT_ROOT / "bin"


def _resolve_prompts_dir(toml_data: dict[str, Any]) -> Path:
    """提示词模板目录（与 bin 同理：打包态在 _MEIPASS 内）。"""
    explicit = _get(toml_data, "storage.prompts_dir", "")
    if explicit:
        p = Path(str(explicit)).expanduser()
        return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        packaged = Path(meipass) / "prompts"
        if packaged.is_dir():
            return packaged
    return PROJECT_ROOT / "prompts"


def _default_user_dir() -> Path:
    override = os.environ.get("SECOND_BRAIN_HOME")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".secondbrain"


def _deploy_root() -> Path:
    """部署根目录 = **exe 所在目录**（打包时）或源码树（开发时）。

    ## 这里绕了一圈，记下来免得再犯（v70az，2026-11-27）

    我一开始以为 `PROJECT_ROOT` 打包后指向 `_internal/`，于是写了
    `PROJECT_ROOT.parent` —— **错了**。`_detect_project_root()` 在
    frozen 时返回的本来就是 `Path(sys.executable).parent`（exe 同级），
    所以 `.parent` 反而指到了 `SecondBrain` 的**上一级**（`Systems666/`），
    配置更找不到了。

    现在直接返回 `PROJECT_ROOT`：它在两种模式下都是"该放配置的目录"。
    保留这个函数是因为**语义清楚**（调用点读起来是"部署根"而不是
    "项目根"），以后真需要区分时改这里一处就够。
    """
    return PROJECT_ROOT


def _candidate_toml_paths() -> list[Path]:
    """配置文件候选（按优先级）：env > **部署根/config** > 用户目录。"""
    candidates = [
        _deploy_root() / "config" / "config.toml",
        _default_user_dir() / "config.toml",
    ]
    env_path = os.environ.get("SECOND_BRAIN_CONFIG")
    if env_path:
        candidates.insert(0, Path(env_path).expanduser())
    return candidates


def _candidate_secret_paths() -> list[Path]:
    """密钥候选，与配置同一套优先级（否则会出现"配置读了 A、密钥写了 B"）。"""
    candidates = [
        _deploy_root() / "config" / "secrets.json",
        _default_user_dir() / "secrets.json",
    ]
    env_path = os.environ.get("SECOND_BRAIN_CONFIG")
    if env_path:
        candidates.insert(0, Path(env_path).expanduser().parent / "secrets.json")
    return candidates


def active_config_path() -> Path:
    """当前生效（或首次运行应当创建）的 config.toml。

    兼容策略：已有部署的配置在 exe 同级，继续优先读它，升级不丢配置；
    全新安装（可能装在 Program Files，不可写）一律落用户目录。
    """
    env_path = os.environ.get("SECOND_BRAIN_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    for p in _candidate_toml_paths():
        if p.exists():
            return p
    return _default_user_dir() / "config.toml"


def active_secret_path() -> Path:
    """密钥文件同理；写回必须用这个路径，否则会出现「保存了却读不到」。

    指定了 `SECOND_BRAIN_CONFIG` 时，密钥跟随配置文件放在同一目录 ——
    配置读 A、密钥写 B 是最隐蔽的一类 bug：保存返回成功，重启后密钥没了。
    """
    env_path = os.environ.get("SECOND_BRAIN_CONFIG")
    if env_path:
        return Path(env_path).expanduser().parent / "secrets.json"
    for p in _candidate_secret_paths():
        if p.exists():
            return p
    return _default_user_dir() / "secrets.json"


def _default_data_dir() -> Path:
    """数据目录默认值：兼容老部署 + 新安装可移植。

    老部署的 config.toml 里 `data_dir = ""`，靠默认值把数据放在 exe 同级
    data/。若把默认值直接改成用户目录，升级后服务会连到一个新建的空库，
    表现为「笔记全不见了」。只要老库还在就继续用它。

    **v68 修**：判定条件从"db 文件存在"改成"**目录存在**"。
    原来的写法有个坑：删掉 `data/secondbrain.db`（比如清空测试数据）之后，
    判定立刻翻转 → 数据目录从 exe 同级 `data/` 跳到 `~/.secondbrain/data/`，
    于是"清空数据"变成"换了一个库"，用户会看到莫名其妙的数据（或空库）。
    现在只要 `data/` 目录还在（安装时就存在），就一直用它。
    """
    legacy = PROJECT_ROOT / "data"
    if legacy.is_dir():
        return legacy
    return _default_user_dir() / "data"


def _default_vault_dir() -> Path:
    """同上：老部署若已有默认库，保留；全新安装才用用户目录。"""
    legacy = PROJECT_ROOT / "data" / "vault"
    if legacy.is_dir():
        return legacy
    return _default_user_dir() / "vault"


def _remember_vault_path(vault: Path) -> None:
    """记下当前有效的 vault，供配置被清空时回退（v70ay）。

    **不记这几类路径**（否则回退会把用户带到错地方）：

    · 源码树 / 安装目录 —— 那是程序自己的目录，不是用户的库。
      事故版本正是把 `PROJECT_ROOT` 当成了 vault。
    · 临时目录 —— 测试造的，进程结束就没了，记了等于把回退指向空。

    这个清单是"防污染"：我调试时就一度把源码树路径写进过这个文件，
    于是后续所有"配置为空"的回退都落到了代码目录。
    """
    try:
        resolved = vault.expanduser().resolve()
    except OSError:
        return

    temp_root = Path(tempfile.gettempdir()).resolve()
    if resolved.is_relative_to(temp_root):
        return
    try:
        if resolved.is_relative_to(PROJECT_ROOT.resolve()):
            return
    except OSError:
        return
    # 必须真的存在且像个库（有一层以上的子目录）—— 空目录不算
    if not resolved.is_dir():
        return

    try:
        marker = _default_user_dir() / "last-vault.txt"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(str(resolved), encoding="utf-8")
    except OSError:
        pass


def _last_known_vault_or_default() -> Path:
    """配置里 vault 为空时该用哪个目录（v70ay，2026-11-27 事故后加）。

    ## 为什么不能直接用默认目录

    事故现场：`config.toml` 的 `[vault] path` 变成 `""` 之后，
    程序把 `PROJECT_ROOT`（安装目录）当成了 vault ——
    用户打开软件看到「库是空的、审阅区没东西」，而他的 20 多篇笔记
    好好躺在 `D:/.../ChaoNaoKu` 里。**看起来就是数据丢了。**

    默认目录（`<user>/.secondbrain/vault` 或 `<安装目录>/data/vault`）
    都是空的，用它等于用"空库"覆盖用户的认知。

    ## 回退顺序

    ① 上次成功启动时记下的 vault（`last-vault.txt`，且目录仍存在）
    ② 老部署的 `<安装目录>/data/vault`
    ③ 用户目录下的默认 vault

    只在"配置为空"时走这条路；配置有值（哪怕指错）一律尊重配置 ——
    否则用户手动改了路径却没生效，那又是另一类难查的问题。
    """
    try:
        marker = _default_user_dir() / "last-vault.txt"
        if marker.is_file():
            saved = Path(marker.read_text(encoding="utf-8").strip())
            if saved.is_absolute() and saved.is_dir():
                # **不要信任陈旧记录**：调试时可能把源码树/临时目录写进去。
                # 落到这两类地方等于让用户看到"空库"，正是事故现象。
                resolved = saved.resolve()
                temp_root = Path(tempfile.gettempdir()).resolve()
                bad = resolved.is_relative_to(temp_root)
                try:
                    bad = bad or resolved.is_relative_to(PROJECT_ROOT.resolve())
                except OSError:
                    pass
                if not bad:
                    return saved
    except OSError:
        pass
    return _default_vault_dir()


def _probe_same_tail(path: Path) -> Path | None:
    """配置里的 vault 路径不存在时，按尾部指纹在其它盘符找同一份库（v58）。

    ## 为什么需要

    用户是**双系统**：同一个 vault 在另一个系统下是 `D:/AllDocument666/
    Systems666/ChaoNaoKu`，在当前系统是 `E:/AllDocument666/Systems666/
    ChaoNaoKu`。配置里存的是另一个系统的写法，当前系统下这个路径不存在。

    而 `config.py:268-269` 明确「配置有值（哪怕指错）一律尊重配置」，
    于是 `main.py` 的 `ensure()` 会把不存在的目录**建出来** ——
    用户看到空库，正是 2026-11-27 那次事故的现象。

    ## 三重条件（缺一不可）

    1. 尾部两段完全匹配（`Systems666/ChaoNaoKu`）—— 防止撞名
    2. 目标目录真实存在
    3. **只命中一个** —— 命中多个说明有歧义，宁可不猜

    不满足就返回 None，调用方保留原路径并记 error（不猜比猜错安全）。

    **本函数不创建任何目录**（与 `VaultConfig.ensure()` 的职责严格分开）。
    """
    parts = path.parts
    if len(parts) < 3:
        return None  # 尾部两段都取不出来，没有可靠指纹
    tail = parts[-2:]  # 如 ('Systems666', 'ChaoNaoKu')

    hits: list[Path] = []
    for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
        drive = f"{letter}:/"
        try:
            if not Path(drive).is_dir():
                continue
        except OSError:
            continue
        # 保留原路径的中间层级（AllDocument666/...），只换盘符
        candidate = Path(drive, *parts[1:])
        if candidate.is_dir() and candidate.parts[-2:] == tail:
            hits.append(candidate)

    if len(hits) == 1:
        return hits[0]
    return None


def _probe_same_path_other_drive(path: Path) -> Path | None:
    """同一路径在其它盘符的唯一命中（v58 双系统通用版）。

    与 `_probe_same_tail` 不同：这里要求**整条路径去掉盘符后完全一致**，
    用于模型目录这类"必须指向同一份文件"的路径（vault 允许只比尾部）。
    """
    parts = path.parts
    if len(parts) < 3:
        return None
    hits: list[Path] = []
    for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
        drive = Path(f"{letter}:/")
        try:
            if not drive.is_dir():
                continue
        except OSError:
            continue
        candidate = Path(drive, *parts[1:])
        if candidate.exists():
            hits.append(candidate)
    return hits[0] if len(hits) == 1 else None


def repair_drive_paths() -> list[str]:
    """启动时修正配置里"另一个系统盘符"的路径并写回（v58）。

    用户双系统：同一份数据在 D: 与 E: 下各写一遍，配置里存的是另一系统的
    写法。vault 已有 `_probe_same_tail` 在内存里兜底，但**不写回配置**，
    界面仍显示错路径；模型目录完全没有兜底 → 引擎报"未安装"。

    只处理"当前路径不存在 + 其它盘符有完全同构的唯一路径"这一种情况，
    绝不猜、绝不创建目录。返回被修正的 TOML 键名列表。
    """
    cfg = get_config()
    fixes: list[tuple[str, Path]] = []
    checks = (
        ("vault.path", cfg.vault.path),
        ("ai.embedding.model_dir", cfg.ai.embedding.model_dir),
        ("asr.model_dir", cfg.asr.model_dir),
    )
    for key, raw in checks:
        if not raw:
            continue
        try:
            p = Path(raw)
            if p.exists():
                continue
            alt = _probe_same_path_other_drive(p)
            if alt is not None:
                fixes.append((key, alt))
        except (OSError, TypeError, ValueError):
            continue
    if not fixes:
        return []
    path = active_config_path()
    done: list[str] = []
    for key, alt in fixes:
        # set_toml_value 只认 [section] key 两段；ai.embedding.model_dir
        # 要拆成 section='ai.embedding'、field='model_dir'
        section, _, field = key.rpartition(".")
        if set_toml_value(path, section, field, alt.as_posix()):
            _cfg_logger.warning(
                "配置路径 %s 在当前系统不存在，已自动改为 %s（双系统盘符差异）", key, alt
            )
            done.append(key)
    if done:
        store.reload()
    return done


@dataclass
class VaultConfig:
    """Obsidian vault 目录配置。"""

    path: Path
    inbox_dir: str = "01_Inbox"
    processed_dir: str = "02_Processed"
    notes_dir: str = "03_Notes"
    assets_dir: str = "assets"
    archive_dir: str = "99_Archive"
    reports_dir: str = "_reports"

    def dir(self, key: str) -> Path:
        """按语义键取子目录绝对路径。"""
        mapping = {
            "inbox": self.inbox_dir,
            "processed": self.processed_dir,
            "notes": self.notes_dir,
            "assets": self.assets_dir,
            "archive": self.archive_dir,
            "reports": self.reports_dir,
        }
        return self.path / mapping[key]

    def ensure(self) -> list[str]:
        """创建工具独占写入的目录树，返回**本次新建**的目录名。

        v58（2026-11-20 用户要求）：「四层 A/B/C/D 架构的文件都放在指定的库里，
        首次运行要在库中建立相应的文件夹」。以前 ensure() 只 mkdir 不吭声，
        首次运行到底建没建、建在哪，用户和日志里都看不到。
        """
        created: list[str] = []
        for key in ("inbox", "processed", "notes", "assets", "archive", "reports"):
            target = self.dir(key)
            existed = target.is_dir()
            target.mkdir(parents=True, exist_ok=True)
            if not existed:
                created.append(key)
        try:
            self.path.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if created:
            _cfg_logger.info("vault 目录已补建：%s（库：%s）", ", ".join(created), self.path)
        return created


@dataclass
class WebConfig:
    host: str = "127.0.0.1"
    port: int = 7688
    allow_lan: bool = False
    token: str | None = None


@dataclass
class OllamaProviderConfig:
    base_url: str = "http://127.0.0.1:11434/v1"
    model: str = "qwen2.5:7b-instruct"
    timeout: int = 300
    # OpenAI 兼容端点用（火山方舟等）；Ollama 本地不需要
    api_key: str = ""
    # Qwen3.5 等 thinking 模型的思考开关（仅 ollama 端点生效，OpenAI 端点自动忽略）。
    # 提取链（链接/音视频/标签）默认关 —— 思考 token 白烧 2/3 时间；
    # 创作链（模板化生成）默认开 —— 质量优先。
    think_extract: bool = False
    think_create: bool = True
    # 分链路模型：空 = 用主 model。素材提取可用小模型求快，AI 创作可用大模型求质。
    model_extract: str = ""
    model_create: str = ""
    # 分链路思考强度（v46）：off/low/medium/high/xhigh/max，空 = 跟随全局
    # `ai.reasoning_effort`。**字段必须在这里声明** —— 否则设置页写进 config.toml
    # 的值读不回来，界面永远显示 auto（v46 自检发现的实际缺陷）。
    effort_extract: str = ""
    effort_create: str = ""
    # 推理预算（v71k）：num_predict = 单次生成最多出多少 token，0 = 不限制。
    # 提取链给 512（只需一个短 JSON），创作链留 0（长度就是产品价值）。
    num_predict_extract: int = 512
    num_predict_create: int = 0
    # 上下文窗口。0 = 不传，用模型自己 `ollama show` 里的 num_ctx。
    num_ctx: int = 0


@dataclass
class EmbeddingConfig:
    model: str = "bge-m3"
    dim: int = 1024
    # v70u 注：本字段**当前未生效** —— encode() 是单条文本接口，
    # 没有批量场景可切。保留是为了将来批量向量化时直接接上，
    # 改它不会影响现在的行为（避免用户误以为能调）。
    batch_size: int = 8
    timeout: int = 60
    # 本地模型目录：设置后优先从该目录加载（离线可用）
    model_dir: Path | None = None


def _parse_model_profiles(value: Any) -> list[dict[str, Any]]:
    """把 ai.model_profiles_json（base64(JSON) 或裸 JSON）解析成 list[dict]。

    用 base64 是为了绕开 TOML 字符串转义（JSON 里的双引号会破坏 TOML 行）。
    同时兼容裸 JSON（老版本/手工编辑）。解析失败一律当空列表 ——
    档案是 UI 便利功能，坏数据不该拖垮整个配置加载。
    """
    import base64 as _b64

    if isinstance(value, list):
        return [d for d in value if isinstance(d, dict)]
    if not value or not isinstance(value, str):
        return []
    text = value
    try:
        text = _b64.b64decode(value, validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        pass  # 不是 base64 → 当裸 JSON 试
    try:
        parsed = json.loads(text)
        return [d for d in parsed if isinstance(d, dict)] if isinstance(parsed, list) else []
    except (ValueError, TypeError):
        return []


@dataclass
class AIConfig:
    # v34：workbuddy 链路已移除（CLI 读不到桌面端认证，永远 auth_required）。
    # 现在主链默认 openai_compat，备链 ollama。
    provider: str = "openai_compat"
    # ---- VideoToNo 配置面板整合（v0.13）----
    # 笔记风格：详细笔记 / 简洁笔记 / 点评分析，影响 AI 生成笔记的结构
    note_style: str = "detailed"
    # 推理强度：auto（自动）/ off（关闭）/ high（高质量）/ max（最强）
    reasoning_effort: str = "auto"
    # 模型档案（v57）：每组记住 {id, name, base_url, models, default_model}，
    # 可保存多个自定义接口。密钥不在这里（在 secrets.json，按 id 存）。
    model_profiles: list[dict[str, Any]] = field(default_factory=list)
    # AI 总结（create 链）当前用哪条档案；空 = 还没配过（回退老的单接口配置）
    profile_active: str = ""
    # 分链路 provider（v0.12）：空 = 跟随 provider。
    # 允许「提取链走本机 ollama 免费求快、创作链走 API 求质量」这种组合。
    provider_extract: str = ""
    # v58：provider_create 已删除 —— 创作链恒走 openai_compat（resolve_chain_provider
    # 硬编码），这个字段从来没人读，留着只会让人以为能切本地。
    auto_fallback: bool = True
    fallback_threshold: int = 3
    # 切到 ollama / 启动时发现本机没在监听，就顺手把 ollama 拉起来（仅回环地址）
    auto_start_ollama: bool = True
    ollama: OllamaProviderConfig = field(default_factory=OllamaProviderConfig)
    openai_compat: OllamaProviderConfig = field(
        default_factory=lambda: OllamaProviderConfig(
            base_url="", model="", timeout=180
        )
    )
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)


@dataclass
class ASRConfig:
    engine: str = "faster-whisper"
    model_size: str = "small"
    # 识别策略：subtitle_first（字幕优先，无字幕才转写）/ asr_only（强制转写）
    recognition_policy: str = "subtitle_first"
    compute: str = "int8"
    # v70（用户 2026-11-22）：「启用 NVIDIA GPU 加速」勾选框。
    #
    # 语义：True = 尝试用 CUDA（device="cuda"）；不可用时**自动降级回 CPU**
    # 并把真实生效的设备写进日志，绝不静默变成"开了却没生效"。
    # 默认 False：本机多数是无独显的笔记本，默认开会让首次转写先等一次
    # CUDA 初始化失败 + 降级，白耽误时间。
    gpu: bool = False
    # GPU 模式下的计算精度。float16 是 CUDA 上最常用的（int8 在 CUDA 上
    # 支持不全，部分显卡会直接报错）。留空 = 按设备自动选。
    gpu_compute: str = "float16"
    #: 同时能跑几个转写任务。
    #:
    #: **这个值现在真的生效**（v70be）。以前队列里硬编码 `asr_workers=1`，
    #: 配置写了 2 也照样串行 —— 界面显示"2 个转写 worker"而实际只有 1 个，
    #: 属于"只写不读的假开关"。现在 `JobQueue.__init__` 会读它。
    #:
    #: 取 1（默认）的理由：faster-whisper 在 CPU 上本来就吃满多核，
    #: 两条并行不会更快，只会互相抢核心；GPU 模式下两份模型副本还容易 OOM。
    #: 只有在多核大内存机器上、且素材很多时才值得调到 2。
    #: 有效范围 1..2（超出会被夹住，不报错）；配 0 会被夹成 1 ——
    #: 池子大小为 0 会让任务永不执行，比报错更难查。
    concurrency: int = 1
    # v70be：**不能硬编码到用户目录**。
    #
    # 原来是 `_default_user_dir()/"data"/"cache"/"audio"`。生产链路（`_build()`）
    # 会显式传入 `data_dir/cache/audio`，所以平时看不出来 —— 但任何**不带参数**
    # 实例化 `ASRConfig()` 的地方（测试、工具脚本、将来新调用点）都会在 C 盘
    # 凭空建出 `~/.secondbrain/data/cache/audio`。
    #
    # 实测：2026-11-27 该空目录 mtime 是当天，而用户用的是便携模式（数据全在 D 盘）。
    # 更糟的是它让"源码态运行"与"部署态运行"落到**两套不同的缓存目录**，
    # 调试时表现为"明明下载过却又要重下"。
    #
    # 现在跟随 `data_dir`（项目数据目录）。
    cache_dir: Path = field(default_factory=lambda: _default_data_dir() / "cache" / "audio")
    # 本地模型目录：设置后优先从该目录加载（离线可用）。
    # 留空则从 HuggingFace Hub 下载（首次运行自动缓存）。
    model_dir: Path | None = None
    # v70ai（批次 3）：A 层 md 正文是否写 `[mm:ss]` 时间轴。
    #
    # 默认开 —— 视频笔记的价值就在「能定位到秒」。关掉只影响**新采集**的
    # 正文渲染，DB 里的 raw_text（纯文本）、FTS 索引、向量一概不受影响，
    # 所以出问题随时可以关，不需要回滚数据。
    timestamp_body: bool = True


@dataclass
class MediaConfig:
    """音频归档策略。

    无论来源是视频直链还是本地文件，抽出的音频都统一落到
    `media_dir/audio/<hash>.mp3`（内容寻址，天然去重）。

    **为什么保留音频而不是视频**：音频是「人耳复核」的唯一载体 ——
    语气、停顿、重音、情绪这些信息在文本里全部丢失。10 分钟音频
    128kbps 约 9.6MB，是原视频的 5%，但换来了换模型重转写、
    人工校对、导出复用的全部可能。

    采样率/码率不按 ASR 的 16kHz 存：那是识别用的，人耳听着会闷。
    """

    dir: Path | None = None  # 默认 data_dir/media
    audio_bitrate: str = "128k"
    audio_sample_rate: int = 44100
    # 抽完音频后是否留原视频。默认不留（省 95% 空间）；
    # 要二次剪辑的人可以打开。
    keep_video: bool = False
    # 单个媒体文件上限，上传和直链下载共用这一个数 —— 两处各写一份
    # 迟早会漂移（改了一个另一个还是旧的），所以只留这一个旋钮。
    # 手机拍的 20 分钟 1080p 约 400MB；再大应该先剪辑，抽音频也很慢。
    max_file_mb: int = 500


@dataclass
class SearchConfig:
    """全文搜索行为（v70ai）。

    两个开关都只为「出问题能立刻退回去」，默认值即新行为。
    """

    #: AND 优先：先用 AND 把全部 token 组合起来查，命中不足才降级 OR。
    #:
    #: 为什么（实测，见 `docs/CHANGELOG_PLAN.md` 批次 1）：
    #: 原来所有 token 一律 OR，导致「老板翻台」返回 3 条，
    #: 其中含无关的「这是我的3位」（因为「翻台」被切成「翻台」「板翻」，
    #: 只要命中任一片段就算匹配）。改成 AND 后只剩 1 条精准结果。
    and_first: bool = True
    #: 降级阈值：AND 命中数 **少于** 这个值时才用 OR 重查。
    #:
    #: **取 1（不是 3）—— 这是实测纠正过的。**
    #: 原计划写「3」，理由是「至少看到几条候选」。真实库实测发现反了：
    #:
    #: | 查询 | AND 命中 | OR 命中 |
    #: |---|---|---|
    #: | 这是我 | 1（精准）| 3（含无关）|
    #: | 老板翻台 | 1 | 2 |
    #: | 一句话结论 | 1 | 2 |
    #:
    #: 阈值 3 意味着「只要 AND 少于 3 条就换成 OR」，
    #: 等于把精准结果扔掉换噪声 —— 恰恰把这个改动的好处抵消掉。
    #: 取 1 的语义是「只在 AND 完全没命中时才降级」，精度优先且不会空。
    degrade_threshold: int = 1

    #: v70av（批次 2）：普通搜索是否再跑一路**向量召回**做语义补足。
    #:
    #: 关掉就退回到纯 BM25，排序与接批次 2 之前逐条一致 —— 这是"出事能
    #: 立刻退回去"的开关，也是排查"两条通道谁排的序"的开关。
    vector_recall: bool = True
    #: 向量相似度下限。低于它的候选**连进融合的资格都没有**。
    #:
    #: **为什么必须有下限**（实测，见 `CHANGELOG_PLAN.md` §9.5 / §23）：
    #: 库只有 5 条时，任何 query 的余弦都落在 0.28~0.63 这个窄带里 ——
    #: 不设下限等于"任何查询都能多返回 2~5 条弱相关"，把原本精准的
    #: 关键词结果冲淡。
    #:
    #: **0.46 是 5 篇真实笔记实测标定的**（不是拍脑袋）：
    #:
    #: | | 最高余弦 |
    #: |---|---|
    #: | 正例最弱（「怎么管理下属」→ 团队工资档位） | **0.498** |
    #: | 负例最强（「量子色动力学的重整化」→ 无关笔记） | **0.429** |
    #:
    #: 分离带 0.429~0.498，取中点 0.463 → 定 0.46。
    #: 原来定 0.50 时，最弱的正例（0.498）差 0.002 被砍掉 ——
    #: 那条查询的首条虽然还对，但靠的是标签字面命中，语义没参与。
    #: 这是"阈值卡在正例边缘"的典型症状：看起来能用，实际漏召回。
    #:
    #: 换 bge-m3 时分布整体偏高（同类正例 0.62 起），这个值要跟着上调到 0.55+。
    #: 库规模变大（几百篇以上）时负例最高分会抬升，也要重标。
    vector_min_score: float = 0.46
    #: 向量召回取多少条候选去融合。200 对个人库（几千篇）足够，
    #: 真到需要更大时才值得上 sqlite-vec。
    vector_top_k: int = 200


@dataclass
class QueueConfig:
    """队列配额与等待估算（批次 4）。

    ## 为什么要有配额

    导入入口是**逐个文件循环**调上传接口的，用户一次拖 100 个素材就是
    100 次请求。没有上限时全部无条件入队 —— 任务栏只显示「等待 99」，
    每条的提示都是「等待转写」，用户不知道自己在第几个、要等到什么时候，
    体感就是「卡住了」（我实测导入 10 个 2 分钟视频要转 10 分钟）。

    ## 为什么按素材算，不按 job 算

    一个素材会依次产生 extract / asr / embed / layout 多个 job。
    按 job 计数的话，配额会随素材内部流程上下波动 —— 同一个素材
    在 asr 阶段占 1 个名额、到 embed 阶段又占 1 个，数字跳来跳去，
    既解释不清也拦不住"100 个素材"这件事。
    """

    #: 同时排队的**素材**上限。0 表示不限制。
    #:
    #: 默认 50：按 2 分钟素材 ≈ 42 秒转写估，50 个约 35 分钟 ——
    #: 再多用户等不下去，也不该让它静默堆着。配置可改。
    max_pending_items: int = 50
    #: ASR 速度：每 1 秒音频需要多少秒转写。
    #:
    #: 实测（7840HS / CPU-only / small int8）：60 秒音频 21 秒，
    #: 即 0.35×。GPU 模式下会快很多，可自行调小。
    asr_realtime_factor: float = 0.35
    #: 排队中的素材如果还没抽音频（`audio_ms = 0`），按这个时长估等待。
    default_media_seconds: int = 120


@dataclass
class OCRConfig:
    """画面文字识别（ASR 的兜底，不是主路径）。

    四档触发（`auto_trigger`）：

    · **asr_empty**（默认）—— 只在 ASR 完全没转出东西时跑。
      典型场景：纯字幕视频、BGM 盖过人声、方言太重。
      抖音上大量视频是「口播 + 大字字幕」，那种情况下 OCR 拿到的是和
      ASR 一样的话，属于纯冗余 —— 所以默认不跑。
    · **sparse** —— ASR 有内容，但**画面上文字多**时也跑（v70ag 新增）。
      解决 PPT / 代码演示 / 软件教学这类「边操作边讲解」的视频：
      ASR 能转出大量字，但关键信息（参数、代码、图层）全在屏幕上。
      判据用「屏幕文字分区统计」而不是「ASR 字密度」——
      实测 22 条口播样本密度下限 189 字/分，用密度永远触发不了。
      详见 `OcrService.probe_text_density()` 与
      `docs/OCR_THRESHOLD_STUDY.md`。
    · **always** —— 每个视频都跑。
    · **off** —— 从不跑。
    """

    enabled: bool = True
    auto_trigger: str = "asr_empty"  # asr_empty | sparse | always | off
    model_tier: str = "mobile"  # mobile | server | auto
    sample_seconds: float = 2.0
    sample_width: int = 1280
    #: `sparse` 档的判据阈值。
    #:
    #: **2026-11-26 用 22 个真实样本重新校准**（17 个 PS 教学 + 5 个口播）：
    #:
    #:   | 判据 | 教学 min | 口播 max | 分离度 |
    #:   |---|---|---|---|
    #:   | edge_lines | 18.2 | 1.8 | **完全分离** |
    #:   | mid_lines  | 12.0 | 8.2 | **完全分离** |
    #:   | mid_chars  | 33.0 | 99.2 | 重叠 66.2 |
    #:
    #: 所以：
    #:   · 主判据 `edge_lines >= 8` —— 17/17 命中、0/5 误杀，最可靠。
    #:     它抓的是「是不是桌面录屏」（有标签栏/任务栏/菜单）。
    #:   · 辅助判据 `mid_lines >= 10` —— 12.0 / 8.2 之间取中点，两侧余量 20%。
    #:     抓的是「屏幕中部确实有正文」，救那些边缘干净的全屏 PPT / 网页截图。
    #:   · `mid_chars` **不再参与判定**（有重叠，会误判），只作为日志信息
    #:     打出来帮排查。原来它是判据之一，但从上线起就没生效过
    #:     （统计口径写成了行数，见 `docs/OCR_THRESHOLD_STUDY.md` §7）。
    #:
    #: 注意：`mid_chars` 那个"误杀"的样本（99.2 字）实际是**软件演示视频**
    #: （代码 + 网页界面），本来就该跑 OCR。所以"从 5 个口播里挑出 1 个
    #: 实际是混合类型的"不是误杀，是判据生效了。
    sparse_edge_lines: float = 8.0
    #: 中部**行数**阈值（v70au）。一屏中部约 12~33 行，10 行算"有正文"。
    sparse_mid_lines: float = 10.0
    #: 中部**字符数** —— 仅用于日志与排查，**不参与判定**。
    #:
    #: 保留它是因为"为什么这个视频跑了 OCR"的排查需要看具体字数；
    #: 而拿它当判据会被"一行超长文字"骗（口播样本有 99.2 字却是单行水印）。
    sparse_mid_chars: float = 60.0
    #: 判定时采样多少帧。每帧 OCR 约 3~11 秒，4 帧约 12~45 秒。
    sparse_probe_frames: int = 4
    #: 是否启用「内容区域检测」（v70ah）。
    #:
    #: 开启后先聚类文本框、取最大连通块当内容区，只对这块做 OCR。
    #: 目的是排除浏览器标签栏、书签栏、任务栏这类界面噪声 ——
    #: 实测一个 PS 教学录屏的 92 行 OCR 结果里，11 行是
    #: 「大会员 / 已关闭弹幕 / 弹幕礼仪> / 花瓣网-陪你做生活的设计师」，
    #: 真正的教学内容一个没抓到。
    #:
    #: 关掉就退回「按 y 切条」的老行为（底部字幕区优先 + 每 5 帧全图）。
    use_content_region: bool = True
    #: 检测内容区时采样几帧（取逐坐标中位数，避免单帧误检）。
    region_probe_frames: int = 3
    # 至少几帧都说同一句话才采信（多帧投票，压掉随机错字）
    vote_min_frames: int = 2
    # 有 ollama 时用本地大模型修 OCR 错字；没在跑就跳过
    # 这些平台自带官方字幕，不需要 OCR
    skip_platforms: str = "bilibili"


@dataclass
class CollectConfig:
    min_chars: int = 200
    web_timeout: int = 20
    batch_limit: int = 100
    cookie_file: Path | None = None
    # v56：正文入库后自动排版用哪条排版提示词。0 = 内置「原始」（保持原文）。
    # 持久化到 config.toml，后端任务能读到；前端下拉选择时写回这里。
    layout_prompt_id: int = 0


@dataclass
class ParserApiConfig:
    """第三方解析 API（可选兜底）。

    平台不给匿名请求返回正文时（抖音/快手/小红书），可以接一个聚合解析服务。
    **默认关闭**：开启意味着把链接发给第三方，必须由用户显式同意。

    `url_template` 支持 `{url}` 占位符，如
    `https://api.example.com/parse?url={url}&key=xxx`；
    不含占位符时自动拼成 `...?url=<encode>`。
    需要放到 header 里的鉴权用 auth_header / auth_value。
    """

    enabled: bool = False
    url_template: str = ""
    auth_header: str = ""
    auth_value: str = ""
    timeout: int = 30


@dataclass
class DuplicateConfig:
    vector_threshold: float = 0.85


@dataclass
class NotifyConfig:
    windows_toast: bool = True


@dataclass
class MaintainConfig:
    weekly_report: bool = True
    weekly_report_weekday: int = 6  # 周日（周一=0）
    weekly_report_hour: int = 21
    # v70u 注：**当前未生效** —— 回顾抽样策略在 recap_service 里是写死的。
    # 要么实现它、要么从这里删掉；留着不读就是假开关。
    recap_sample: str = "weighted_unreferenced"
    #: 回收站保留天数（批次 9）。**0 = 永久保留**，不做任何清理。
    #:
    #: 默认 30 天：够用户在"删错了"之后想起来找回来，又不至于让
    #: `data/trash` 无限膨胀（视频素材一条就是几十 MB）。
    #: 判空不是 0 以外的负数 —— 负数按 0 处理（`core/trash._keep_days`）。
    trash_keep_days: int = 30


def resolve_chain_provider(cfg: Any, kind: str) -> str:
    """这条 AI 链用哪个 provider —— **唯一真相源**（v73）。

    规则：分链覆盖（`ai.provider_<kind>`）非空就用它，否则跟随全局
    `ai.provider`。出厂全局是 `openai_compat`，所以**全新安装两条链都走 API**；
    用户显式写 `provider_extract = "ollama"` 则提取链回本地（向后兼容，
    也是一键回滚开关）。

    以前 `ai_service._provider()` 和 `settings._chain_provider()` 各自硬编码
    "创作 API / 提取本地"，而 settings 接口又让用户写 `provider_extract`
    ——写了不读的假开关。三处现在都委托到这个函数。
    """
    # 创作链是产品硬约束：AI 总结只走外接 API（本地 9B 写不出够用摘要，
    # `test_create_chain_rejects_local_model` 守着）。不能因为全局 provider
    # 被切到 ollama 就跟着跑本地 —— 那会让 effort/think 读错配置段。
    # 用户全局切 ollama 只影响提取链（标签/检索/报表）。
    if kind == "create":
        return "openai_compat"
    global_p = str(getattr(getattr(cfg, "ai", None), "provider", "") or "openai_compat")
    per = str(getattr(getattr(cfg, "ai", None), "provider_extract", "") or "").strip()
    return per if per in ("ollama", "openai_compat") else global_p


@dataclass
class AppConfig:
    vault: VaultConfig
    web: WebConfig
    ai: AIConfig
    asr: ASRConfig
    media: MediaConfig
    ocr: OCRConfig
    search: SearchConfig
    queue: QueueConfig
    collect: CollectConfig
    parser: ParserApiConfig
    duplicate: DuplicateConfig
    notify: NotifyConfig
    maintain: MaintainConfig
    data_dir: Path
    db_path: Path
    cache_dir: Path
    bin_dir: Path
    prompts_dir: Path
    user_dir: Path

    @property
    def media_dir(self) -> Path:
        """音频 / 采样帧 / OCR 结果的持久目录。

        与 `cache_dir` 严格分开：cache 是可清区，media 是归档区。
        用户在设置里点「清理缓存」时不能碰到这里。
        """
        return self.media.dir if self.media.dir else (self.data_dir / "media")


# --------------------------------------------------------------------------
# TOML 读取（Python 3.11+ 自带 tomllib）
# --------------------------------------------------------------------------

try:  # pragma: no cover - Python < 3.11 兜底
    import tomllib as _toml
except ModuleNotFoundError:  # pragma: no cover
    _toml = None  # type: ignore[assignment]


#: 配置读取过程中遇到的问题（目前只有「TOML 语法错误，已降级抢救」）。
#:
#: 存在的理由：`print` 到 stderr 在打包后的 exe 里**没人看得见**
#: （双击启动，stderr 进虚空）。用户只知道"我改的设置没生效"，
#: 却不知道该改哪里。现在 `/api/capabilities` 和设置页会把它显示出来。
#:
#: 每次 `_read_toml` 失败都会 append；`ConfigStore.reload()` 前会清空，
#: 所以它反映的是**最近一次加载**的状态，不会越积越多。
_CONFIG_PROBLEMS: list[dict[str, Any]] = []


def config_problems() -> list[dict[str, Any]]:
    """最近一次加载配置时遇到的问题（空列表 = 一切正常）。

    返回副本，调用方改了也不影响内部状态。
    """
    return [dict(p) for p in _CONFIG_PROBLEMS]


def clear_config_problems() -> None:
    """清空问题记录（`reload` 前调用）。"""
    _CONFIG_PROBLEMS.clear()


#: 用哪个 TOML 解析器（环境变量 `SECOND_BRAIN_TOML_PARSER`）。
#:
#: - `auto`（默认）：用自带解析器（`core/toml_parser.py`）；`tomllib` 可用时
#:   **同时**用标准库解析一遍并比对，结果以 `tomllib` 为准、差异记一条问题。
#: - `builtin`：只用自带解析器（差分测试 / 排查用）。
#: - `tomllib`：只用标准库（老行为，出错时整份回退）。
#:
#: 为什么默认走自带解析器：`tomllib` 只会说"文件坏了"然后什么都不给 ——
#: 一份 200 行的配置错 1 行，用户所有设置一起失效。自带解析器能在语法
#: 错误处继续往下读。而 `auto` 又用 `tomllib` 当裁判，确保它**每次加载
#: 都真的在跑**（不是躺在 except 里等人踩雷），任何差异都可见。
_TOML_PARSER_MODE = (
    os.environ.get("SECOND_BRAIN_TOML_PARSER", "auto").strip().lower() or "auto"
)


def _log_config_problem(msg: str) -> None:
    print(f"[config] {msg}", file=sys.stderr)


def _read_toml(path: Path) -> dict[str, Any]:
    """读配置。语法错误不再导致"整份失效"。

    ## 三条路径

    | 情况 | 行为 |
    |---|---|
    | 解析成功 | 直接返回（绝大多数） |
    | 有语法错误 | **尽力解析**：坏行跳过，其余照读，问题记进 `_CONFIG_PROBLEMS` |
    | 完全读不了 | 空 dict + 问题记录（不是静默回退） |

    ## 为什么需要 `_CONFIG_PROBLEMS`

    `print` 到 stderr 在打包后的 exe 里没人看得见（双击启动，stderr 进虚空）。
    用户只知道"我改的设置没生效"，不知道原因。现在 `/api/capabilities`
    和设置页会把它显示出来。

    ## 历史

    原来这里是 `if 严格失败: return {}`，而在这行 return **之后**还写着
    一整段降级解析 —— 死代码。2026-11-26 我自己踩了一次：某个 section
    出现两遍 `model_dir`，于是 `batch_limit` 一直是最初的 100，
    排查了半天以为是代码 bug。
    """
    if not path.exists():
        return {}
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        msg = f"配置文件 {path} 不是 UTF-8 编码（{exc}），无法读取"
        _log_config_problem(msg)
        _CONFIG_PROBLEMS.append(
            {
                "path": str(path),
                "error": str(exc),
                "salvaged_sections": [],
                "message": msg,
            }
        )
        return {}

    # BOM 吃掉（Windows 记事本另存会带）
    if text.startswith("\ufeff"):
        text = text[1:]

    data, problems, mode_used = _parse_toml_text(text)

    if problems:
        names = _flat_sections(data)
        first = problems[0]
        detail = "；".join(p["message"] for p in problems[:3])
        more = f" 等 {len(problems)} 处" if len(problems) > 3 else ""
        msg = (
            f"配置文件 {path} 有语法错误（第 {first['line']} 行第 {first['col']} 列："
            f"{first['message']}{more}），已尽量抢救出 {len(names)} 项设置；"
            f"以下内容可能没生效：{detail}"
        )
        _log_config_problem(msg)
        _CONFIG_PROBLEMS.append(
            {
                "path": str(path),
                "error": detail,
                "line": first["line"],
                "col": first["col"],
                "problems": problems,
                "salvaged_sections": names,
                "parser": mode_used,
                "message": msg,
            }
        )
    return data


def _parse_toml_text(
    text: str,
) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
    """按 `_TOML_PARSER_MODE` 解析，返回 `(数据, 问题列表, 实际用的解析器)`。"""
    from app.core import toml_parser as builtin

    mode = _TOML_PARSER_MODE

    if mode == "tomllib" and _toml is not None:
        try:
            return _toml.loads(text), [], "tomllib"
        except Exception as exc:  # noqa: BLE001
            # 标准库拒绝 → 用自带解析器抢救（这是唯一能给出"部分结果"的路）
            data, problems = builtin.parse_with_recovery(text)
            if not problems:
                problems = [{"line": 1, "col": 1, "message": str(exc)}]
            return data, problems, "builtin(recovery)"

    if mode == "builtin" or _toml is None:
        data, problems = builtin.parse_with_recovery(text)
        return data, problems, "builtin"

    # -- auto：两边都跑，tomllib 当裁判 --------------------------------
    #
    # 为什么两边都跑、而不是"自带解析器成功就不用标准库"：
    #   ① 自带解析器有 bug 时，不比对就发现不了（会静默给错值）；
    #   ② 自带解析器**太严格**时，不比对就会错杀合法配置。
    # 两个方向都要判，所以必须都跑。
    data, problems = builtin.parse_with_recovery(text)
    try:
        ref: dict[str, Any] | None = _toml.loads(text)
        ref_error: str = ""
    except Exception as exc:  # noqa: BLE001
        ref, ref_error = None, str(exc)

    # 情况一：标准库接受 → 以它为准（它是参照实现）
    if ref is not None:
        if not problems and _toml_equal(data, ref):
            # 两边一致：最理想，无问题记录
            return data, [], "builtin+tomllib"
        # 有分歧：可能是我们太严格（错杀），也可能是结果不同
        if problems:
            msg = (
                f"配置解析器与标准库不一致：我们报错（{problems[0]['message']}）"
                f"但 tomllib 接受。已采用标准库结果。这是个 bug，请反馈。"
            )
        else:
            msg = (
                "配置解析器与标准库结果不一致（这是个 bug，请反馈）。"
                "已采用标准库结果。"
            )
        _log_config_problem(msg)
        return (
            ref,
            [{"line": 1, "col": 1, "message": msg}],
            "tomllib(override)",
        )

    # 情况二：标准库拒绝 → 用我们的抢救结果（这是唯一能给出部分答案的路）
    if problems:
        return data, problems, "builtin"
    # 我们没发现问题但标准库明确拒绝 → 保守：仍返回我们的结果，
    # 同时把标准库的错误报出来（让用户知道文件确实有问题）
    msg = (
        f"tomllib 认为配置有错（{ref_error}），但我们解析通过了。"
        f"结果仅供参考，请检查文件。"
    )
    _log_config_problem(msg)
    return data, [{"line": 1, "col": 1, "message": msg}], "builtin(warn)"


def _toml_equal(a: Any, b: Any) -> bool:
    """递归比较，`nan` 视为相等（浮点语义，不是解析差异）。

    另外要区分 `bool` 与 `int`：Python 里 `True == 1` 成立，
    但配置里写 `true` 和 `1` 是两回事。
    """
    if isinstance(a, float) and isinstance(b, float):
        if math.isnan(a) and math.isnan(b):
            return True
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        if a.keys() != b.keys():
            return False
        return all(_toml_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return False
        return all(_toml_equal(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


def _flat_sections(data: dict[str, Any], prefix: str = "") -> list[str]:
    """列出所有「叶子项」的完整路径（`ai.embedding.model_dir` 这种）。

    用于提示文案：用户要知道的是「模型路径那几项保住了没有」，
    而不是"抢救出 5 个顶层段"——`[ai.embedding]` 展开后顶层只有 `ai`，
    那个数字对排查没有任何帮助。
    """
    out: list[str] = []
    for key, val in data.items():
        path = f"{prefix}{key}"
        if isinstance(val, dict):
            sub = _flat_sections(val, prefix=f"{path}.")
            out.extend(sub if sub else [path])
        else:
            out.append(path)
    return out


def _get(data: dict[str, Any], path: str, default: Any) -> Any:
    """按 "a.b" 取值。

    **空字符串视为未配置**——配置文件里写 `key = ""` 的语义是"用默认值"，
    而不是"把路径设成空"（否则 sqlite 会报 unable to open database file）。
    """
    cur: Any = data
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    if cur is None:
        return default
    if isinstance(cur, str) and not cur.strip():
        return default
    return cur


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
    if isinstance(value, int):
        return bool(value)
    return default


def _as_int(value: Any, default: int) -> int:
    try:
        if isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float) -> float:
    try:
        if isinstance(value, bool):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_list(value: Any, default: list[str]) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value]
    return list(default)


def _is_toml_scalar(value: Any) -> bool:
    """这个值该不该按 TOML 原生标量写（不加引号）。

    只有 `int` / `float` / `bool` 算 —— 字符串必须加引号（且转义），
    否则 `batch_limit = 4` 这种会被写成一串裸字符。
    注意 `bool` 是 `int` 的子类，但两个分支都要处理，所以先判 `bool`。
    """
    return isinstance(value, (bool, int, float))


def _toml_literal(value: Any) -> str:
    """把标量转成 TOML 字面量文本。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    # float 要避免写成 `4.0` 之外的怪格式（repr 在 Python 3 里是合法的 TOML）
    return repr(value)


def _is_deployed_config(path: Path) -> bool:
    """这个路径是不是**用户真实在用的** config.toml（v70ay）。

    判定口径（宁可误判为"是"，也不放行写真实配置）：

    ① 路径在一个临时目录下 → 不是（测试自己造的）
    ② 路径在源码树里 → 不是（源码树只有 config.example.toml）
    ③ 其余（部署目录 exe 同级的、用户目录的）→ **是**

    第 ③ 条故意宽：把用户的配置误判成"真实"只会让某个测试红一次，
    反过来则会静默改掉用户数据 —— 两者代价差太多。
    """
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        return False

    temp_root = Path(tempfile.gettempdir()).resolve()
    if resolved.is_relative_to(temp_root):
        return False
    # 源码树（backend 的上一级）
    try:
        if resolved.is_relative_to(PROJECT_ROOT.resolve()):
            return False
    except OSError:
        pass
    return True


def set_toml_value(
    path: Path, section: str, key: str, value: Any, *, raw: bool = False
) -> bool:
    """线程安全的配置写入（v58：加进程内锁，防并发丢更新）。"""
    with _CONFIG_WRITE_LOCK:
        return _set_toml_value_unlocked(path, section, key, value, raw=raw)


def _set_toml_value_unlocked(
    path: Path, section: str, key: str, value: Any, *, raw: bool = False
) -> bool:
    """就地更新 config.toml 里的某个键，保留注释与排版。

    只做最小改动：找到 `[section]` 段里的 `key = ...` 就替换，
    段内没有就插在段头之后；整个 section 都没有就追加到文件末尾。
    raw=True 时值不加引号（用于写入裸 true/false/数字）。

    ## 护栏：不许在测试进程里写真实配置（v70ay，2026-11-27 事故）

    事故现场：真实 `config.toml` 的 `[vault] path` 变成 `""`，
    程序把安装目录当库，用户打开看到「库空了」（数据一篇没丢）。

    代码里没有任何地方写 `[vault] path`，所以只能是**整份配置被覆盖**或
    **某个测试脚本误把真实配置当目标**。这里是唯一的单键写入口，
    在测试进程里（`PYTEST_CURRENT_TEST` 存在）拒绝写部署目录的配置。

    **为什么拦在这里而不是 `active_config_path()`**：
    后者是纯读函数，很多用例只是读一下就触发 —— 拦那里会让 22 个
    无关用例红掉，反而逼着人去放宽护栏。危险的是**写**，就在写处拦。
    """
    if os.environ.get("PYTEST_CURRENT_TEST") and _is_deployed_config(path):
        raise RuntimeError(
            f"测试进程试图写真实用户配置 {path} —— 这就是 11-27 事故的成因。"
            "请用 tmp_path 造自己的配置，或显式设 SECOND_BRAIN_CONFIG 指向临时文件。"
        )
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False

    lines = text.splitlines()
    header = f"[{section}]"
    start = None
    for i, line in enumerate(lines):
        if line.strip() == header:
            start = i
            break

    # TOML 双引号字符串的转义（v69k 修）。
    #
    # **这里原来直接拼引号，不转义** —— 于是写 Windows 路径就出事：
    #   set_toml_value(p, "ai.embedding", "model_dir", r"C:\Users\me\models")
    # 写出来的是 `model_dir = "C:\Users\me\models"`，其中 `\U` 是 TOML 的
    # Unicode 转义前缀 → 解析直接报 `Invalid hex value`，
    # 而 `_build()` 的处理是**整个文件回退内置默认值**：
    # 用户所有设置（模型、路径、开关）一起失效，界面却什么都不说。
    #
    # 实测触发路径：下载嵌入模型后写 model_dir（2026-11-22）。
    # 修法：按 TOML spec 转义反斜杠 / 引号 / 控制字符。
    if raw:
        new_line = f"{key} = {value}"
    elif _is_toml_scalar(value):
        # **数字和布尔值不加引号**（v70aq 修）。
        #
        # 原来 `raw=False` 时一律加双引号，于是：
        #   set_toml_value(p, "collect", "batch_limit", 4)
        # 写出 `batch_limit = "4"` —— 类型从 int 变成 str。
        # 下游 `_as_int` 能容错所以看不出问题，但配置文件本身就错了：
        # 用户手工改成 `batch_limit = 4` 之后又变成 `"4"`，来回漂移。
        # 而且 `_get()` 返回字符串会让任何 `if cfg.x:` 的真值判断出错
        # （`"false"` 是真值）。
        #
        # 注意：显式 `raw=True` 仍然优先，向后兼容老调用方。
        new_line = f"{key} = {_toml_literal(value)}"
    else:
        esc = (
            str(value)
            .replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
            .replace("\t", "\\t")
        )
        new_line = f'{key} = "{esc}"'
    if start is None:
        suffix = "" if not lines else "\n"
        head = text.rstrip() + suffix + f"\n[{section}]\n{new_line}\n"
        return _commit_toml(path, head.rstrip("\n").splitlines())

    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].strip().startswith("["):
            end = j
            break

    for k in range(start + 1, end):
        stripped = lines[k].strip()
        # **必须精确匹配键名**（v46 修复）。
        # 原来写的是 `stripped.startswith(key)`：写 `model` 时，
        # `model_create = ...` / `model_extract = ...` 也以 "model" 开头，
        # 会被当成同一个键替换掉 —— 真正的 `model` 行没动，于是段里出现
        # 两个 `model = ...`，整份 config.toml 变成非法 TOML，
        # 程序启动时回退内置默认值（用户所有设置静默失效）。
        if "=" not in stripped:
            continue
        if stripped.split("=", 1)[0].strip() == key:
            lines[k] = new_line
            return _commit_toml(path, lines)

    lines.insert(start + 1, new_line)
    return _commit_toml(path, lines)


#: v58：配置/密钥写的进程内锁。
#: 单进程 + single_instance，不需要文件锁；但没有它，并发设置请求会
#: 丢更新（A 读旧文本 → B 写 → A 写覆盖 B）。
_CONFIG_WRITE_LOCK = threading.RLock()


def _atomic_write(path: Path, text: str, *, mode: int | None = None) -> bool:
    """写文件到同目录 tmp，再 os.replace 原子替换（v58 / T1.9）。

    原来的 `path.write_text()` 是**先截断再写**：断电/磁盘满会留半截
    config.toml，下次启动整份回退默认值（v46 事故：所有设置静默失效）。

    临时文件必须在**同目录** —— 跨盘 rename 会退化成 copy+delete，
    就不是原子操作了（core/vault.py:314-315 记过这个坑）。
    """
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        if mode is not None:
            try:
                os.chmod(tmp, mode)
            except OSError:
                pass
        os.replace(tmp, path)
        return True
    except OSError as exc:
        print(f"[config] 写入 {path} 失败：{exc}", file=sys.stderr)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _commit_toml(path: Path, lines: list[str]) -> bool:
    """把新内容写回配置，**先验证合法再落盘**。

    ## 为什么需要这一道

    历史上有两次「写配置把文件写坏」的事故，都是**写的时候不知道写坏了**：

      · v46：`startswith(key)` 误匹配 → 同一段出现两个 `model = ...`
      · v70aq：某个 section 里出现两遍 `model_dir`（我自己踩的）

    两次的结果都是整份 config.toml 变成非法 TOML，而当时的处理是
    「回退内置默认值」—— 用户模型路径、采集上限、阈值全部失效，
    界面上只字不提。

    现在写之前先用**真解析器**验证一遍：新内容能解析才落盘，
    不能解析就**一个字节都不动**并返回 False。调用方拿到 False
    会告诉用户"写入失败"，而不是留下一个坏文件等下次启动炸。

    注意 `_salvage_toml` 不能用作校验 —— 它天生容错（故意跳过坏行），
    用它校验等于永远通过。
    """
    text = "\n".join(lines) + "\n"
    if _toml is not None:
        try:
            _toml.loads(text)
        except Exception as exc:  # noqa: BLE001
            print(
                f"[config] 拒绝写入 {path}：新内容不是合法 TOML（{exc}）。"
                f"原文件保持不变。",
                file=sys.stderr,
            )
            return False
    # v58：原子写（tmp + os.replace），不再先截断原文件
    return _atomic_write(path, text)


def ensure_web_token() -> str | None:
    """LAN 模式下保证有一个 web_token；没有就生成一个存进 secrets.json。

    **为什么必须有**：`main.py` 的鉴权中间件条件是
    `if cfg.web.token and _is_api(...)` —— token 为空时**整个鉴权分支被跳过**，
    等于 LAN 模式下全部 API 裸奔（任何人可以读你的笔记、改设置、删文件）。

    原来的表现是"用户手工在 config.toml 里设 allow_lan=true，
    但忘了配 token" → 静默裸奔。现在启动时自动补上令牌并落盘，
    设置页的「分享链接」会带上它。
    """
    import secrets as _secrets

    existing = read_secret("web_token").strip()
    if existing:
        return existing
    token = _secrets.token_urlsafe(32)
    save_secret("web_token", token)
    return token


def save_secret(name: str, value: str) -> Path:
    """线程安全的密钥写入（v58：与配置写共用同一把锁）。"""
    with _CONFIG_WRITE_LOCK:
        return _save_secret_unlocked(name, value)


def _save_secret_unlocked(name: str, value: str) -> Path:
    """把密钥写入 secrets.json（与 config.toml 分开，避免误提交）。

    Windows 下对新值启用 DPAPI 加密（信封结构），非 Windows 回退明文。
    已经以明文保存的项在原位保持不动，直到下次被覆写 —— 平滑迁移，
    不会因为升级导致用户已有 Key 全部失效。
    """
    target = active_secret_path()
    data: dict[str, Any] = {}
    if target.exists():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    if value:
        from app.core import secret_box

        data[name] = secret_box.protect(value)
    else:
        # 清空密钥：直接移除该项，不留空信封
        data.pop(name, None)
    # v58：原子写 + 0600 权限（chmod 在 replace 之前对 tmp 做，
    # 保证落地的文件一开始就是 0600，不留"先可读写再改权限"的窗口）。
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _atomic_write(target, text, mode=0o600)
    return target


def read_secret(name: str) -> str:
    """读一个密钥（不存在返回空串）。写侧是 save_secret，读侧必须同源。

    平台登录态 Cookie 之类的敏感项不进 Config 对象：Config 会被各处引用、
    可能出现在诊断输出里；单独按需读更不容易泄露。

    兼容三类历史数据：加密信封（DPAPI/明文信封）、旧版明文字符串。
    """
    from app.core import secret_box

    for path in [active_secret_path(), *_candidate_secret_paths()]:
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            raw = data.get(name)
            if raw is None:
                continue
            if secret_box.is_envelope(raw):
                try:
                    return secret_box.unprotect(raw)
                except secret_box.SecretBoxError:
                    # 解不开（换机器/换账户）→ 当作没有，让上层提示重新填写，
                    # 绝不返回密文或让整页配置崩溃
                    continue
            return str(raw)
    return ""


def mask_secret(value: str) -> str:
    """脱敏显示：只保留末 4 位。"""
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{'*' * 8}{value[-4:]}"


class ConfigStore:
    """配置加载器（线程安全，支持 reload）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._config: AppConfig | None = None

    # -- 路径定位 ---------------------------------------------------------
    def _candidate_toml_paths(self) -> list[Path]:
        return _candidate_toml_paths()

    def _candidate_secret_paths(self) -> list[Path]:
        return _candidate_secret_paths()

    def _seed_config(self) -> None:
        """首次运行：把包内模板播种到用户可写目录。

        以前写 exe 同级 config/，装到 Program Files 会直接失败。
        只有所有候选路径都不存在时才会调用，因此不会覆盖已有部署。
        """
        template = _bundled_config_template()
        if template is None:
            return
        target = active_config_path()
        if target.exists():
            return
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                template.read_text(encoding="utf-8"), encoding="utf-8"
            )
            print(f"[SecondBrain] 已生成配置文件：{target}")
        except OSError as exc:
            print(f"[SecondBrain] 配置文件生成失败（将使用默认配置）：{exc}")

    def _load_raw(self) -> tuple[dict[str, Any], dict[str, Any]]:
        toml_data: dict[str, Any] = {}
        for path in self._candidate_toml_paths():
            if path.exists():
                toml_data = _read_toml(path)
                break
        else:
            # 没有任何配置文件（典型场景：exe 首次运行）→ 用包内模板播种一份
            self._seed_config()
            for path in self._candidate_toml_paths():
                if path.exists():
                    toml_data = _read_toml(path)
                    break

        secrets: dict[str, Any] = {}
        # 读与写必须同源：active_secret_path 会跟随 SECOND_BRAIN_CONFIG，
        # 找不到再退回候选列表（兼容把密钥放别处的老部署）。
        for path in [active_secret_path(), *self._candidate_secret_paths()]:
            if path.exists():
                try:
                    secrets = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    secrets = {}
                break
        return toml_data, secrets

    # -- 构建 -------------------------------------------------------------
    def _build(self) -> AppConfig:
        toml_data, secrets = self._load_raw()

        # v70az：**把"配置从哪读的"打进日志**。
        #
        # 排查用户报的三个问题时（库是空的 / B站字幕永远取不到 /
        # 系统通知前台也弹），我在"配置到底读的哪个文件"上绕了好几轮 ——
        # 因为程序**从不记录**自己用了哪份 config/secrets。
        # 表现出来就是"我改了配置没生效"，但没有任何线索指方向。
        #
        # 这种"来源不明"的排查成本极高，一行日志就能省掉。
        _cfg_logger.info(
            "配置来源：config=%s（存在=%s） secrets=%s（存在=%s） 部署根=%s",
            active_config_path(),
            active_config_path().is_file(),
            active_secret_path(),
            active_secret_path().is_file(),
            _deploy_root(),
        )

        user_dir = _default_user_dir()
        user_dir.mkdir(parents=True, exist_ok=True)

        vault_raw = str(_get(toml_data, "vault.path", "") or "").strip()
        # 配置里 `path = ""` 等同于"没配" —— 用上次有效的 vault（不是安装目录）。
        #
        # v70ay（2026-11-27 事故）：这里以前直接把空串喂给 `_get` 的默认值，
        # 而 `_get` 见键存在就返回空串，于是 `Path("")` → `.`（当前目录），
        # 再被下面的 `not is_absolute()` 分支拼成 `PROJECT_ROOT` ——
        # 结果是程序把**程序自己的安装目录**当 vault 用。
        # 用户看到「库空了」，而他的数据在 `ChaoNaoKu` 里好好的。
        #
        # 空值必须显式走回退，不能靠 `_get` 的 fallback（它不兜空串）。
        vault_path = (
            Path(vault_raw).expanduser() if vault_raw else _last_known_vault_or_default()
        )
        # v58（双系统）：配置有值但目录不存在 → 换盘符找同一份库。
        # 不做这一步，`ensure()` 会把不存在的目录建出来，用户看到空库。
        if vault_raw and not vault_path.is_dir():
            alt = _probe_same_tail(vault_path)
            if alt is not None:
                _cfg_logger.warning(
                    "vault 配置路径 %s 在当前系统不存在，已自动定位到 %s（双系统盘符差异）",
                    vault_path, alt,
                )
                vault_path = alt
            else:
                _cfg_logger.error(
                    "vault 配置路径 %s 不存在，且在其它盘符也找不到尾部匹配的目录。"
                    "程序会按配置创建它 —— 如果这不是你想要的，请检查 [vault] path。",
                    vault_path,
                )

        env_vault = os.environ.get("SECOND_BRAIN_VAULT")
        if env_vault:
            vault_path = Path(env_vault).expanduser()
        if not vault_path.is_absolute():
            vault_path = (PROJECT_ROOT / vault_path).resolve()

        vault = VaultConfig(
            path=vault_path,
            inbox_dir=_get(toml_data, "vault.inbox_dir", "01_Inbox"),
            processed_dir=_get(toml_data, "vault.processed_dir", "02_Processed"),
            notes_dir=_get(toml_data, "vault.notes_dir", "03_Notes"),
            assets_dir=_get(toml_data, "vault.assets_dir", "assets"),
            archive_dir=_get(toml_data, "vault.archive_dir", "99_Archive"),
            reports_dir=_get(toml_data, "vault.reports_dir", "_reports"),
        )
        # v70ay：记下这个 vault，下次配置被清空时能回退到它，
        # 而不是默默用空目录让用户以为库丢了。
        _remember_vault_path(vault_path)

        data_dir = Path(
            _get(toml_data, "storage.data_dir", str(_default_data_dir()))
        ).expanduser()
        if not data_dir.is_absolute():
            data_dir = (PROJECT_ROOT / data_dir).resolve()
        data_dir.mkdir(parents=True, exist_ok=True)

        db_path = Path(
            _get(toml_data, "storage.db_path", str(data_dir / "secondbrain.db"))
        )
        # 环境变量优先（脚本/工具可以指向别的库）
        env_db = os.environ.get("SECOND_BRAIN_DB")
        if env_db:
            db_path = Path(env_db).expanduser().expanduser()
        if not db_path.is_absolute():
            db_path = (PROJECT_ROOT / db_path).resolve()

        allow_lan = _as_bool(_get(toml_data, "web.allow_lan", False), False)
        # v72b：save_secret 写的是 DPAPI 信封，直接取 dict 会得到 str(dict)，
        # 拼进分享链接会坏、和请求头也永远对不上。必须走 read_secret 解密，
        # 它同时兼容旧版明文；信封解不开时返回空串，让上层提示重新生成。
        token = read_secret("web_token") or _get(toml_data, "web.token", None)

        web = WebConfig(
            host=_get(toml_data, "web.host", "127.0.0.1"),
            port=_as_int(_get(toml_data, "web.port", 7688), 7688),
            allow_lan=allow_lan,
            token=str(token) if token else None,
        )

        # v34：workbuddy 字段已移除。旧 config.toml 里的 [ai.workbuddy] 段
        # 会被**静默忽略**（这里不读它，也不报错）——用户升级不用手改配置。
        # 推理强度：只认四个合法值，其他一律回退 auto（避免拼错导致下游崩溃）
        _effort = str(_get(toml_data, "ai.reasoning_effort", "auto") or "auto")
        if _effort not in {"auto", "off", "high", "max"}:
            _effort = "auto"

        ai = AIConfig(
            provider=_get(toml_data, "ai.provider", "openai_compat"),
            note_style=str(_get(toml_data, "ai.note_style", "detailed") or "detailed"),
            reasoning_effort=_effort,
            # 档案是 list[dict]，TOML 不适合直接表达 → 存成 JSON 字符串
            # 键名以 ai_profiles.py 的 PROFILES_KEY 为准（`ai_profiles_json`）；
            # 早期版本曾用 `model_profiles_json`，这里保留兼容读取。
            model_profiles=_parse_model_profiles(
                _get(toml_data, "ai.ai_profiles_json", "")
                or _get(toml_data, "ai.model_profiles_json", "")
            ),
            profile_active=str(_get(toml_data, "ai.ai_profile_active", "") or ""),
            provider_extract=_get(toml_data, "ai.provider_extract", ""),
            auto_fallback=_as_bool(_get(toml_data, "ai.auto_fallback", True), True),
            auto_start_ollama=_as_bool(
                _get(toml_data, "ai.auto_start_ollama", True), True
            ),
            fallback_threshold=_as_int(
                _get(toml_data, "ai.fallback_threshold", 3), 3
            ),
            ollama=OllamaProviderConfig(
                base_url=_get(
                    toml_data, "ai.ollama.base_url", "http://127.0.0.1:11434/v1"
                ),
                model=_get(toml_data, "ai.ollama.model", "qwen2.5:7b-instruct"),
                timeout=_as_int(_get(toml_data, "ai.ollama.timeout", 300), 300),
                # 分链路模型与思考开关（就地控件写这里）
                think_extract=bool(
                    _get(toml_data, "ai.ollama.think_extract", False)
                ),
                think_create=bool(_get(toml_data, "ai.ollama.think_create", True)),
                model_extract=str(
                    _get(toml_data, "ai.ollama.model_extract", "") or ""
                ),
                model_create=str(
                    _get(toml_data, "ai.ollama.model_create", "") or ""
                ),
                effort_extract=str(
                    _get(toml_data, "ai.ollama.effort_extract", "") or ""
                ),
                effort_create=str(
                    _get(toml_data, "ai.ollama.effort_create", "") or ""
                ),
                num_predict_extract=_as_int(
                    _get(toml_data, "ai.ollama.num_predict_extract", 512), 512
                ),
                num_predict_create=_as_int(
                    _get(toml_data, "ai.ollama.num_predict_create", 0), 0
                ),
                num_ctx=_as_int(_get(toml_data, "ai.ollama.num_ctx", 0), 0),
            ),
            openai_compat=OllamaProviderConfig(
                base_url=_get(toml_data, "ai.openai_compat.base_url", ""),
                model=_get(toml_data, "ai.openai_compat.model", ""),
                timeout=_as_int(_get(toml_data, "ai.openai_compat.timeout", 180), 180),
                # 密钥优先从 secrets.json 取（不落在 config.toml 里）。
                # 必须走 read_secret：save_secret 在 Windows 上写的是加密信封 dict，
                # 直接 secrets.get(...) 拿到的是 {"alg":..,"ciphertext":..} 这种字典，
                # str() 之后会被当成一段「假的 api key」发给接口（401 且查不出来）。
                api_key=str(
                    read_secret("ark_api_key")
                    or read_secret("openai_api_key")
                    or _get(toml_data, "ai.openai_compat.api_key", "")
                    or ""
                ),
                think_extract=bool(
                    _get(toml_data, "ai.openai_compat.think_extract", False)
                ),
                think_create=bool(
                    _get(toml_data, "ai.openai_compat.think_create", True)
                ),
                model_extract=str(
                    _get(toml_data, "ai.openai_compat.model_extract", "") or ""
                ),
                model_create=str(
                    _get(toml_data, "ai.openai_compat.model_create", "") or ""
                ),
                effort_extract=str(
                    _get(toml_data, "ai.openai_compat.effort_extract", "") or ""
                ),
                effort_create=str(
                    _get(toml_data, "ai.openai_compat.effort_create", "") or ""
                ),
            ),
            embedding=EmbeddingConfig(
                model=_get(toml_data, "ai.embedding.model", "bge-m3"),
                dim=_as_int(_get(toml_data, "ai.embedding.dim", 1024), 1024),
                batch_size=_as_int(_get(toml_data, "ai.embedding.batch_size", 8), 8),
                model_dir=(
                    Path(_get(toml_data, "ai.embedding.model_dir", ""))
                    if _get(toml_data, "ai.embedding.model_dir", "")
                    else None
                ),
            ),
        )

        _policy = str(_get(toml_data, "asr.recognition_policy", "subtitle_first") or "subtitle_first")
        if _policy not in {"subtitle_first", "asr_only"}:
            _policy = "subtitle_first"

        asr = ASRConfig(
            engine=_get(toml_data, "asr.engine", "faster-whisper"),
            # 老配置可能留着已移出目录的小档（tiny / base，均 <200MB）。
            # 用户明确要求「200MB 以下不考虑」→ 归一到目录里的合法档位，
            # 免得照着老值去 Hub 下载一个 75MB 的模型。
            model_size=normalize_model_id(
                _get(toml_data, "asr.model_size", "small")
            ),
            recognition_policy=_policy,
            compute=_get(toml_data, "asr.compute", "int8"),
            gpu=bool(_get(toml_data, "asr.gpu", False)),
            gpu_compute=_get(toml_data, "asr.gpu_compute", "float16"),
            concurrency=_as_int(_get(toml_data, "asr.concurrency", 1), 1),
            timestamp_body=bool(_get(toml_data, "asr.timestamp_body", True)),
            cache_dir=Path(
                _get(
                    toml_data,
                    "asr.cache_dir",
                    str(data_dir / "cache" / "audio"),
                )
            ),
            model_dir=(
                Path(_get(toml_data, "asr.model_dir", ""))
                if _get(toml_data, "asr.model_dir", "")
                else None
            ),
        )

        media = MediaConfig(
            dir=(
                Path(_get(toml_data, "media.dir", ""))
                if _get(toml_data, "media.dir", "")
                else None
            ),
            audio_bitrate=str(_get(toml_data, "media.audio_bitrate", "128k")),
            audio_sample_rate=_as_int(
                _get(toml_data, "media.audio_sample_rate", 44100), 44100
            ),
            keep_video=_as_bool(_get(toml_data, "media.keep_video", False), False),
            max_file_mb=_as_int(_get(toml_data, "media.max_file_mb", 500), 500),
        )

        ocr = OCRConfig(
            enabled=_as_bool(_get(toml_data, "ocr.enabled", True), True),
            auto_trigger=str(_get(toml_data, "ocr.auto_trigger", "asr_empty")),
            sparse_edge_lines=float(_get(toml_data, "ocr.sparse_edge_lines", 8.0)),
            sparse_mid_lines=float(_get(toml_data, "ocr.sparse_mid_lines", 10.0)),
            sparse_mid_chars=float(_get(toml_data, "ocr.sparse_mid_chars", 60.0)),
            sparse_probe_frames=int(_get(toml_data, "ocr.sparse_probe_frames", 4)),
            use_content_region=_as_bool(
                _get(toml_data, "ocr.use_content_region", True), True
            ),
            region_probe_frames=int(_get(toml_data, "ocr.region_probe_frames", 3)),
            model_tier=str(_get(toml_data, "ocr.model_tier", "mobile")),
            sample_seconds=_as_float(
                _get(toml_data, "ocr.sample_seconds", 2.0), 2.0
            ),
            sample_width=_as_int(_get(toml_data, "ocr.sample_width", 1280), 1280),
            vote_min_frames=_as_int(
                _get(toml_data, "ocr.vote_min_frames", 2), 2
            ),
            skip_platforms=str(
                _get(toml_data, "ocr.skip_platforms", "bilibili") or "bilibili"
            ),
        )

        search = SearchConfig(
            and_first=_as_bool(_get(toml_data, "search.and_first", True), True),
            degrade_threshold=_as_int(
                _get(toml_data, "search.degrade_threshold", 1), 1
            ),
            vector_recall=_as_bool(
                _get(toml_data, "search.vector_recall", True), True
            ),
            vector_min_score=_as_float(
                _get(toml_data, "search.vector_min_score", 0.46), 0.46
            ),
            vector_top_k=_as_int(_get(toml_data, "search.vector_top_k", 200), 200),
        )

        queue_cfg = QueueConfig(
            max_pending_items=_as_int(
                _get(toml_data, "queue.max_pending_items", 50), 50
            ),
            asr_realtime_factor=_as_float(
                _get(toml_data, "queue.asr_realtime_factor", 0.35), 0.35
            ),
            default_media_seconds=_as_int(
                _get(toml_data, "queue.default_media_seconds", 120), 120
            ),
        )

        cookie_file = _get(toml_data, "collect.cookie_file", None)
        collect = CollectConfig(
            min_chars=_as_int(_get(toml_data, "collect.min_chars", 200), 200),
            web_timeout=_as_int(_get(toml_data, "collect.web_timeout", 20), 20),
            batch_limit=_as_int(_get(toml_data, "collect.batch_limit", 100), 100),
            cookie_file=Path(cookie_file) if cookie_file else None,
            layout_prompt_id=_as_int(
                _get(toml_data, "collect.layout_prompt_id", 0), 0
            ),
        )

        parser = ParserApiConfig(
            enabled=_as_bool(_get(toml_data, "parser.enabled", False), False),
            url_template=str(_get(toml_data, "parser.url_template", "") or "").strip(),
            auth_header=str(_get(toml_data, "parser.auth_header", "") or "").strip(),
            auth_value=str(secrets.get("parser_api_auth") or ""),
            timeout=_as_int(_get(toml_data, "parser.timeout", 30), 30),
        )

        duplicate = DuplicateConfig(
            vector_threshold=_as_float(
                _get(toml_data, "duplicate.vector_threshold", 0.85), 0.85
            )
        )
        notify = NotifyConfig(
            windows_toast=_as_bool(
                _get(toml_data, "notify.windows_toast", True), True
            )
        )
        maintain = MaintainConfig(
            weekly_report=_as_bool(
                _get(toml_data, "maintain.weekly_report", True), True
            ),
            weekly_report_weekday=_as_int(
                _get(toml_data, "maintain.weekly_report_weekday", 6), 6
            ),
            weekly_report_hour=_as_int(
                _get(toml_data, "maintain.weekly_report_hour", 21), 21
            ),
            recap_sample=_get(
                toml_data, "maintain.recap_sample", "weighted_unreferenced"
            ),
            trash_keep_days=_as_int(
                _get(toml_data, "maintain.trash_keep_days", 30), 30
            ),
        )

        # 环境变量覆盖（打包发行版用）
        env_provider = os.environ.get("SECOND_BRAIN_AI_PROVIDER")
        if env_provider:
            ai.provider = env_provider
        env_port = os.environ.get("SECOND_BRAIN_PORT")
        if env_port:
            web.port = _as_int(env_port, web.port)
        env_allow_lan = os.environ.get("SECOND_BRAIN_ALLOW_LAN")
        if env_allow_lan is not None:
            web.allow_lan = _as_bool(env_allow_lan, web.allow_lan)

        # 模型下载走 HuggingFace Hub；国内网络可设 HF_ENDPOINT 指向镜像。
        # 放在这里设置，保证无论从哪入口启动都生效。
        hf_endpoint = os.environ.get("HF_ENDPOINT") or _get(
            toml_data, "model.hf_endpoint", ""
        )
        if hf_endpoint and not os.environ.get("HF_ENDPOINT"):
            os.environ["HF_ENDPOINT"] = hf_endpoint
        if hf_endpoint:
            os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

        cfg = AppConfig(
            vault=vault,
            web=web,
            ai=ai,
            asr=asr,
            media=media,
            ocr=ocr,
            search=search,
            queue=queue_cfg,
            collect=collect,
            parser=parser,
            duplicate=duplicate,
            notify=notify,
            maintain=maintain,
            data_dir=data_dir,
            db_path=db_path,
            cache_dir=data_dir / "cache",
            bin_dir=_resolve_bin_dir(toml_data),
            prompts_dir=_resolve_prompts_dir(toml_data),
            user_dir=user_dir,
        )
        return cfg

    # -- 公共接口 ---------------------------------------------------------
    def get(self) -> AppConfig:
        with self._lock:
            if self._config is None:
                self._config = self._build()
            return self._config

    def reload(self) -> AppConfig:
        """重读 config.toml，并**就地更新**已有配置对象（返回同一个对象）。

        ## 为什么是就地更新，不是换一个新对象（v69k 修）

        原来写的是 `self._config = self._build()` —— 新建一个 AppConfig 替换旧的。
        问题是：**十多个服务在 `__init__` 里存了 `self.cfg = get_config()`**，
        拿到的是那个旧对象的引用。替换之后它们手上的 `self.cfg` 永远停在旧值：

          · 下载完嵌入模型 → 写 model_dir → reload → 服务仍读旧目录
            → `backend` 一直是 `hash`（静默降级成哈希兜底），界面还显示"已缓存"；
          · 换转写模型档位 → 服务仍按旧 model_size 加载；
          · 改分区/仓库路径同理。

        这些都是"改了配置但没生效"，而且**不报错**，最难自查。

        就地更新（把新对象的字段逐个赋给旧对象）之后，所有持有引用的地方
        自动看到新值，不需要每个服务都加 `self.cfg = get_config()`。

        注意：**嵌套的子配置对象也会被替换成新实例**（如 `cfg.ai` 换了新对象），
        所以缓存了 `self.cfg.ai` 这种深层引用的地方仍然会读到旧值 ——
        这类缓存不该做，本仓库也没有（都是存 `self.cfg` 整体）。
        """
        with self._lock:
            # 每次重读前清空问题记录 —— 它反映的是**最近一次加载**的状态，
            # 不清空的话修好文件后旧的告警会一直挂着。
            clear_config_problems()
            fresh = self._build()
            old = self._config
            if old is None:
                self._config = fresh
                return fresh
            # dataclass 字段逐个就地赋值（不替换 self._config 本身）
            for f in fields(AppConfig):
                setattr(old, f.name, getattr(fresh, f.name))
            return old

    def set_runtime(self, **kwargs: Any) -> AppConfig:
        """运行时修改配置（设置页用）。

        v0.11：同时**落盘**到 config.toml —— 以前只改内存，重启就回到旧值，
        界面显示与实际行为不一致（用户反馈「AI 切换没起作用」就是这么来的）。
        """
        with self._lock:
            cfg = self.get()
            toml = active_config_path()

            if "provider" in kwargs:
                cfg.ai.provider = str(kwargs["provider"])
                set_toml_value(toml, "ai", "provider", cfg.ai.provider)
            if "allow_lan" in kwargs:
                cfg.web.allow_lan = bool(kwargs["allow_lan"])
                # 直接传 bool：新的 set_toml_value 会写成裸 true/false，
                # 不需要再靠 raw=True 手拼字符串
                set_toml_value(toml, "web", "allow_lan", cfg.web.allow_lan)
            if "auto_fallback" in kwargs:
                cfg.ai.auto_fallback = bool(kwargs["auto_fallback"])
                # 直接传 bool：新的 set_toml_value 会写成裸 true/false，
                # 不需要再靠 raw=True 手拼字符串
                set_toml_value(toml, "ai", "auto_fallback", cfg.ai.auto_fallback)
            if "auto_start_ollama" in kwargs:
                cfg.ai.auto_start_ollama = bool(kwargs["auto_start_ollama"])
                # 直接传 bool：新的 set_toml_value 会写成裸 true/false，
                # 不需要再靠 raw=True 手拼字符串
                set_toml_value(toml, "ai", "auto_start_ollama", cfg.ai.auto_start_ollama)
            if "vault_path" in kwargs:
                # **拒绝空值/无效值**（v70ay，2026-11-27 事故）。
                #
                # 事故经过：真实库的 config.toml 里 `[vault] path` 被写成了 `""`，
                # 于是程序回退到 `<部署目录>/vault`（空目录）——
                # 用户看到的是「审阅区空的、库里什么都没有」，而他的数据
                # 好好躺在 `ChaoNaoKu` 里。
                #
                # 空值在这里毫无意义：`Path("")` 会变成 `.`（当前目录），
                # 而配置文件里写 `path = ""` 表示"用默认目录"——
                # 两者语义不同却都能通过校验，是这次事故的根源。
                #
                # 现在要求**绝对路径 + 目录真实存在**，否则保持原值并记日志。
                # vault 是数据根，指错等于让用户以为库丢了，代价太大。
                raw = str(kwargs["vault_path"] or "").strip()
                candidate = Path(raw).expanduser() if raw else None
                if candidate is not None and candidate.is_absolute() and candidate.is_dir():
                    cfg.vault.path = candidate
                    cfg.vault.ensure()
                    # v73：原来只改内存不写盘 —— 切库当前会话看着成功，
                    # 重启后 config.toml 还是旧路径，笔记又写回旧库，
                    # 用户以为"切换失效/数据丢失"。同方法里 provider/allow_lan
                    # 都写了盘，vault 是数据根更该写。
                    set_toml_value(toml, "vault", "path", str(candidate))
                    try:
                        _remember_vault_path(candidate)
                    except Exception:  # noqa: BLE001 - 记忆文件失败不影响主流程
                        pass
                else:
                    import logging as _logging

                    _logging.getLogger(__name__).warning(
                        "拒绝设置 vault 路径（要求绝对路径且目录存在）：%r —— 保持原值 %s",
                        raw or "<空>",
                        cfg.vault.path,
                    )
            if "token" in kwargs and kwargs["token"]:
                cfg.web.token = str(kwargs["token"])
            return cfg


store = ConfigStore()


def get_config() -> AppConfig:
    return store.get()
