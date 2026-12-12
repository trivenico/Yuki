"""Small YAML configuration loader with safe environment overrides."""
import ipaddress
import os
import re
from pathlib import Path
from urllib.parse import urlsplit
import yaml

from core.portable_paths import config_path as resolve_config_path, ensure_private_directory, workspace_path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config.yaml"


def _bounded_int(value, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise RuntimeError(f"Expected an integer from {minimum} to {maximum}.")
    return value


def _bool_setting(env_name, raw, key, default=False):
    value = os.environ.get(env_name)
    if value is not None:
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}: return True
        if normalized in {"0", "false", "no", "off"}: return False
        raise RuntimeError(f"{env_name} must be true or false.")
    value = raw.get(key, default)
    if not isinstance(value, bool): raise RuntimeError(f"{key} must be true or false.")
    return value


def _string_list(raw, key):
    value = raw.get(key, [])
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise RuntimeError(f"{key} must be a list of non-empty strings.")
    if len(value) > 100: raise RuntimeError(f"{key} may contain at most 100 entries.")
    return list(dict.fromkeys(x.strip() for x in value))


def _mcp_servers(raw):
    value = raw.get("mcp_servers", [])
    if not isinstance(value, list) or len(value) > 20:
        raise RuntimeError("mcp_servers must be a list with at most 20 entries.")
    result = []
    seen = set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"name", "endpoint", "allowed_hosts", "allowed_tools"}:
            raise RuntimeError("Each MCP server must contain only name, endpoint, allowed_hosts, and allowed_tools.")
        name, endpoint = item.get("name"), item.get("endpoint")
        hosts, tools = item.get("allowed_hosts"), item.get("allowed_tools")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name) or name in seen:
            raise RuntimeError("MCP server names must be unique simple identifiers.")
        if not isinstance(endpoint, str) or not endpoint.startswith("https://") or len(endpoint) > 2048:
            raise RuntimeError("MCP endpoint must be a bounded HTTPS URL.")
        if (not isinstance(hosts, list) or not hosts or len(hosts) > 20
                or any(not isinstance(h, str) or not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", h) for h in hosts)):
            raise RuntimeError("MCP allowed_hosts must be a non-empty list of hostnames.")
        if (not isinstance(tools, list) or len(tools) > 100
                or any(not isinstance(t, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", t) for t in tools)):
            raise RuntimeError("MCP allowed_tools must be a list of simple tool names.")
        result.append({"name": name, "endpoint": endpoint, "allowed_hosts": list(dict.fromkeys(hosts)),
                       "allowed_tools": list(dict.fromkeys(tools))})
        seen.add(name)
    return result


def load_config(path=None):
    selected_config_path = Path(path) if path else resolve_config_path()
    if path is None and not selected_config_path.exists():
        # Wheels carry a non-secret default template. Create the user's first
        # config atomically without overwriting a file created by another process.
        template = Path(__file__).with_name("default_config.yaml")
        try:
            ensure_private_directory(selected_config_path.parent)
            # Exclusive creation prevents concurrent first-run processes from
            # replacing one another's config. Restrict the file even when the
            # user's umask is permissive; preserve permissions on an existing
            # parent directory rather than silently changing shared directories.
            descriptor = os.open(
                selected_config_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as target:
                    target.write(template.read_text(encoding="utf-8"))
                    target.flush()
                    os.fsync(target.fileno())
                if os.name == "posix":
                    selected_config_path.chmod(0o600)
                    directory_fd = os.open(selected_config_path.parent, os.O_RDONLY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
            except Exception:
                selected_config_path.unlink(missing_ok=True)
                raise
        except FileExistsError:
            pass
        except OSError as exc:
            raise RuntimeError("Cannot initialize Yuki's user configuration.") from exc
    try:
        raw = yaml.safe_load(selected_config_path.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise RuntimeError(f"Cannot read configuration file: {selected_config_path}") from exc
    except yaml.YAMLError as exc:
        raise RuntimeError("Configuration YAML is invalid.") from exc
    if not isinstance(raw, dict): raise RuntimeError("Configuration must be a YAML mapping.")
    workspace_value = os.environ.get("YUKI_WORKSPACE", raw.get("workspace", "./yuki_workspace"))
    if not isinstance(workspace_value, str) or not workspace_value.strip():
        raise RuntimeError("workspace must be a non-empty path.")
    workspace = Path(workspace_value).expanduser()
    if not workspace.is_absolute(): workspace = workspace_path(str(workspace))
    base_url = os.environ.get("YUKI_OLLAMA_BASE_URL", str(raw.get("ollama_base_url", "http://127.0.0.1:11434"))).strip().rstrip("/")
    try:
        parsed_url = urlsplit(base_url)
        hostname = parsed_url.hostname
        # Accessing .port validates malformed/out-of-range port values.
        parsed_url.port
        is_loopback_name = hostname == "localhost"
        if hostname:
            try:
                is_loopback_name = is_loopback_name or ipaddress.ip_address(hostname).is_loopback
            except ValueError:
                pass
        safe_transport = parsed_url.scheme == "https" or (
            parsed_url.scheme == "http" and is_loopback_name
        )
        if (not safe_transport or not hostname or parsed_url.username or parsed_url.password
                or parsed_url.query or parsed_url.fragment):
            raise ValueError("unsafe URL")
    except ValueError as exc:
        raise RuntimeError("Ollama URL must be HTTPS or loopback HTTP, with no credentials, query, or fragment.") from exc
    github_roots_raw = os.environ.get("YUKI_GITHUB_ALLOWED_ROOTS")
    if github_roots_raw is not None:
        github_roots = [item.strip() for item in github_roots_raw.split(os.pathsep) if item.strip()]
        if len(github_roots) > 50:
            raise RuntimeError("YUKI_GITHUB_ALLOWED_ROOTS may contain at most 50 paths.")
    else:
        github_roots = _string_list(raw, "github_allowed_roots")
    storage_backend = os.environ.get("YUKI_STORAGE_BACKEND", str(raw.get("storage_backend", "sqlite"))).strip().lower()
    if storage_backend not in {"sqlite", "postgres"}:
        raise RuntimeError("storage_backend must be sqlite or postgres.")
    database_url = os.environ.get("YUKI_DATABASE_URL", str(raw.get("database_url", ""))).strip()
    if storage_backend == "postgres":
        try:
            database_parsed = urlsplit(database_url)
            database_host = database_parsed.hostname
            database_parsed.port
            if database_parsed.scheme not in {"postgres", "postgresql"} or not database_host or database_parsed.username is None or database_parsed.password is None:
                raise ValueError("invalid PostgreSQL URL")
            local_database = database_host in {"localhost", "127.0.0.1", "::1"}
            query_options = dict(item.split("=", 1) for item in database_parsed.query.split("&") if "=" in item)
            if not local_database and query_options.get("sslmode") not in {"require", "verify-ca", "verify-full"}:
                raise ValueError("remote PostgreSQL requires TLS")
        except ValueError as exc:
            raise RuntimeError("YUKI_DATABASE_URL must be a valid PostgreSQL URL; remote databases require TLS.") from exc
    elif database_url:
        raise RuntimeError("YUKI_DATABASE_URL is only valid when storage_backend is postgres.")
    database_pool_min = _bounded_int(raw.get("database_pool_min", 1), 1, 50)
    database_pool_max = _bounded_int(raw.get("database_pool_max", 10), database_pool_min, 50)
    model = os.environ.get("YUKI_OLLAMA_MODEL", str(raw.get("ollama_model", ""))).strip()
    if len(model) > 120: raise RuntimeError("ollama_model is too long.")
    language_behavior = str(raw.get("language_behavior", "auto_detect")).strip().lower()
    if language_behavior != "auto_detect": raise RuntimeError("language_behavior must be auto_detect.")
    voice_style = str(raw.get("voice_style", "japanese_anime_female_english")).strip().lower()
    if voice_style not in {"natural_realistic_female", "japanese_anime_female_english"}:
        raise RuntimeError("voice_style is unsupported.")
    tts_backend = os.environ.get("YUKI_TTS_BACKEND", str(raw.get("tts_backend", "piper"))).strip().lower()
    if tts_backend not in {"piper", "pyttsx3", "kokoro"}:
        raise RuntimeError("tts_backend must be piper, pyttsx3, or kokoro.")
    kokoro_model_dir = os.environ.get("YUKI_KOKORO_MODEL_DIR", str(raw.get("kokoro_model_dir", ""))).strip()
    kokoro_lexicon_path = os.environ.get("YUKI_KOKORO_LEXICON_PATH", str(raw.get("kokoro_lexicon_path", ""))).strip()
    if len(kokoro_model_dir) > 1024 or len(kokoro_lexicon_path) > 1024:
        raise RuntimeError("Kokoro model and lexicon paths must be at most 1024 characters.")
    kokoro_voice = str(raw.get("kokoro_voice", "af_bella")).strip()
    if kokoro_voice not in {"af_bella", "af_nicole", "af_sarah", "af_sky", "bf_emma", "bf_isabella"}:
        raise RuntimeError("kokoro_voice must be a supported English female preset.")
    kokoro_speed = raw.get("kokoro_speed", 1.0)
    if isinstance(kokoro_speed, bool) or not isinstance(kokoro_speed, (int, float)) or not 0.5 <= kokoro_speed <= 2.0:
        raise RuntimeError("kokoro_speed must be between 0.5 and 2.0.")
    spoken_reply_policy = str(raw.get("spoken_reply_policy", "every_reply_when_voice_mode_active")).strip().lower()
    if spoken_reply_policy != "every_reply_when_voice_mode_active": raise RuntimeError("spoken_reply_policy is unsupported.")
    provider = os.environ.get("YUKI_PROVIDER", str(raw.get("provider", "openai"))).strip().lower()
    if provider not in {"openai", "ollama", "gemini", "hybrid"}:
        raise RuntimeError("provider must be one of: openai, ollama, gemini, hybrid.")
    openai_model = os.environ.get("YUKI_OPENAI_MODEL", str(raw.get("openai_model", "gpt-4.1-mini"))).strip()
    if not openai_model or len(openai_model) > 120:
        raise RuntimeError("openai_model must be non-empty and at most 120 characters.")
    raw_timeout = os.environ.get("YUKI_PROVIDER_TIMEOUT_SECONDS", raw.get("provider_timeout_seconds", 45))
    try:
        provider_timeout = float(raw_timeout)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("provider_timeout_seconds must be a number from 1 to 120.") from exc
    if isinstance(raw_timeout, bool) or not 1 <= provider_timeout <= 120:
        raise RuntimeError("provider_timeout_seconds must be a number from 1 to 120.")
    archive_enabled = _bool_setting(
        "YUKI_TASK_EVENT_ARCHIVE_ENABLED", raw, "task_event_archive_enabled", False,
    )
    archive_retention_raw = os.environ.get(
        "YUKI_TASK_EVENT_ARCHIVE_RETENTION_DAYS", raw.get("task_event_archive_retention_days", 365),
    )
    if (isinstance(archive_retention_raw, bool)
            or not isinstance(archive_retention_raw, (int, str))
            or isinstance(archive_retention_raw, str) and re.fullmatch(r"[0-9]+", archive_retention_raw) is None):
        raise RuntimeError("task_event_archive_retention_days must be an integer.")
    try:
        archive_retention_days = int(archive_retention_raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("task_event_archive_retention_days must be an integer from 1 to 36500.") from exc
    archive_retention_days = _bounded_int(archive_retention_days, 1, 36500)
    archive_batch_raw = os.environ.get(
        "YUKI_TASK_EVENT_ARCHIVE_BATCH_SIZE", raw.get("task_event_archive_batch_size", 50),
    )
    if (isinstance(archive_batch_raw, bool)
            or not isinstance(archive_batch_raw, (int, str))
            or isinstance(archive_batch_raw, str) and re.fullmatch(r"[0-9]+", archive_batch_raw) is None):
        raise RuntimeError("task_event_archive_batch_size must be an integer.")
    try:
        archive_batch_size = int(archive_batch_raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("task_event_archive_batch_size must be an integer from 1 to 500.") from exc
    archive_batch_size = _bounded_int(archive_batch_size, 1, 500)
    archive_poll_raw = os.environ.get(
        "YUKI_TASK_EVENT_ARCHIVE_POLL_INTERVAL_SECONDS",
        raw.get("task_event_archive_poll_interval_seconds", 2.0),
    )
    try:
        archive_poll_interval = float(archive_poll_raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("task_event_archive_poll_interval_seconds must be from 0.1 to 3600.") from exc
    if isinstance(archive_poll_raw, bool) or not 0.1 <= archive_poll_interval <= 3600:
        raise RuntimeError("task_event_archive_poll_interval_seconds must be from 0.1 to 3600.")
    return {
        "name": "Yuki", "workspace": str(workspace.resolve()),
        "storage_backend": storage_backend, "database_url": database_url,
        "task_event_archive_enabled": archive_enabled,
        "task_event_archive_retention_days": archive_retention_days,
        "task_event_archive_batch_size": archive_batch_size,
        "task_event_archive_poll_interval_seconds": archive_poll_interval,
        "database_pool_min": database_pool_min, "database_pool_max": database_pool_max,
        "language_behavior": language_behavior, "voice_style": voice_style,
        "spoken_reply_policy": spoken_reply_policy,
        "voice_enabled": _bool_setting("YUKI_VOICE_ENABLED", raw, "voice_enabled", False),
        "security_lab_enabled": _bool_setting("YUKI_SECURITY_LAB_ENABLED", raw, "security_lab_enabled", False),
        "sandbox_enabled": _bool_setting("YUKI_SANDBOX_ENABLED", raw, "sandbox_enabled", False),
        "gmail_enabled": _bool_setting("YUKI_GMAIL_ENABLED", raw, "gmail_enabled", False),
        "firewall_enabled": _bool_setting("YUKI_FIREWALL_ENABLED", raw, "firewall_enabled", False),
        "firewall_dry_run": _bool_setting("YUKI_FIREWALL_DRY_RUN", raw, "firewall_dry_run", True),
        "wakeword_enabled": _bool_setting("YUKI_WAKEWORD_ENABLED", raw, "wakeword_enabled", False),
        "plugin_discovery_enabled": _bool_setting("YUKI_PLUGIN_DISCOVERY_ENABLED", raw, "plugin_discovery_enabled", False),
        "trusted_plugin_modules": _string_list(raw, "trusted_plugin_modules"),
        "github_allowed_roots": [str(Path(p).expanduser().resolve()) for p in github_roots],
        "mcp_servers": _mcp_servers(raw),
        "recon_allowlisted_targets": _string_list(raw, "recon_allowlisted_targets"),
        "sandbox_allowed_images": _string_list(raw, "sandbox_allowed_images"),
        "web_allowed_hosts": _string_list(raw, "web_allowed_hosts"),
        "provider": provider, "openai_model": openai_model,
        "provider_timeout_seconds": provider_timeout,
        "ollama_base_url": base_url, "ollama_model": model,
        "stt_model": str(raw.get("stt_model", "small")),
        "tts_rate": _bounded_int(raw.get("tts_rate", 170), 80, 260),
        "max_agent_steps": _bounded_int(raw.get("max_agent_steps", 3), 1, 5),
        "tts_backend": tts_backend,
        "piper_model_path": str(raw.get("piper_model_path", "")),
        "kokoro_model_dir": kokoro_model_dir,
        "kokoro_lexicon_path": kokoro_lexicon_path,
        "kokoro_voice": kokoro_voice,
        "kokoro_speed": float(kokoro_speed),
        "wakeword_model_path": str(raw.get("wakeword_model_path", "")),
    }
