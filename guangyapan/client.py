import json
import time
import os
import re
import glob
import shutil
import hashlib
import uuid
import threading
import urllib.request
import urllib.error
from collections import OrderedDict
from typing import Dict, Any, Optional, List, Tuple
from .hash_utils import calculate_gcid_cid, calculate_file_md5, calculate_all_hashes


def _atomic_write_json(file_path: str, data: Dict[str, Any], mode: int = 0o600):
    """Atomically write JSON to disk via same-directory temp file + fsync + os.replace."""
    abs_path = os.path.abspath(file_path)
    parent_dir = os.path.dirname(abs_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    tmp_path = f"{abs_path}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        try:
            os.chmod(tmp_path, mode)
        except Exception:
            pass
        os.replace(tmp_path, abs_path)
        try:
            os.chmod(abs_path, mode)
        except Exception:
            pass
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def get_config_score(file_path: str) -> int:
    """Helper to check the completeness and validity of a config file."""
    if not file_path or not os.path.isfile(file_path):
        return -1
    try:
        if os.path.getsize(file_path) < 10:
            return -1
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return -1
        score = 0
        if data.get("access_token") and str(data.get("access_token")).strip():
            score += 15
        if data.get("refresh_token") and str(data.get("refresh_token")).strip():
            score += 15
        if data.get("sub") and str(data.get("sub")).strip():
            score += 5
        if data.get("download_dir") and str(data.get("download_dir")).strip():
            score += 20
        if data.get("strm_config") and isinstance(data.get("strm_config"), dict):
            strm_cfg = data.get("strm_config", {})
            if strm_cfg.get("output_dir") or strm_cfg.get("cloud_parent_id") or strm_cfg.get("cloud_folder_path"):
                score += 25
            else:
                score += 10
        if data.get("web_password_hash") and str(data.get("web_password_hash")).strip():
            score += 10
        if data.get("max_concurrent_downloads"):
            score += 5
        if data.get("file_page_size"):
            score += 5
        return score
    except Exception:
        return -1


def resolve_config_path(preferred_path: str = None) -> str:
    """
    Intelligently resolves and protects the persistent config.json path for fnOS.
    Guarantees user settings (download_dir, strm_config, tokens, web_password, etc.)
    are persistently preserved in @appdata and never overwritten during FPK version updates.
    """
    # 1. If an explicit custom absolute path is provided, respect it
    if preferred_path and preferred_path != "config.json" and os.path.isabs(preferred_path):
        target_path = preferred_path.replace("\\", "/")
    elif os.environ.get("CONFIG_PATH") and os.environ.get("CONFIG_PATH").strip():
        target_path = os.environ.get("CONFIG_PATH").strip().replace("\\", "/")
    else:
        # Determine the primary persistent data directory in fnOS
        candidate_data_dirs = []
        if os.environ.get("TRIM_PKGVAR"):
            candidate_data_dirs.append(os.environ.get("TRIM_PKGVAR"))
        candidate_data_dirs.append("/var/apps/guangyapan/var")
        candidate_data_dirs.extend(glob.glob("/vol*/@appdata/guangyapan"))
        candidate_data_dirs.append("/usr/local/apps/@appdata/guangyapan")

        chosen_dir = None
        for d in candidate_data_dirs:
            if d and (os.path.isdir(d) or os.path.islink(d)):
                chosen_dir = d
                break

        if not chosen_dir:
            vol_roots = glob.glob("/vol*")
            if vol_roots:
                chosen_dir = os.path.join(vol_roots[0], "@appdata", "guangyapan").replace("\\", "/")
            elif os.path.isdir("/var/apps/guangyapan"):
                chosen_dir = "/var/apps/guangyapan/var"
            else:
                base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                chosen_dir = base_dir

        target_path = os.path.join(chosen_dir, "config.json").replace("\\", "/")

    target_dir = os.path.dirname(os.path.abspath(target_path))
    try:
        os.makedirs(target_dir, exist_ok=True)
        try:
            os.chmod(target_dir, 0o755)
        except Exception:
            pass
    except Exception:
        pass

    target_score = get_config_score(target_path)

    if target_score > 0:
        try:
            bak_path = target_path + ".bak"
            shutil.copy2(target_path, bak_path)
            try:
                os.chmod(target_path, 0o600)
                os.chmod(bak_path, 0o600)
            except Exception:
                pass
        except Exception:
            pass
        return target_path

    candidate_files = [target_path + ".bak"]
    candidate_files.extend(glob.glob("/vol*/@appdata/guangyapan/config.json"))
    candidate_files.extend(glob.glob("/vol*/@appdata/guangyapan/config.json.bak"))
    candidate_files.extend(glob.glob("/vol*/@appcenter/guangyapan/config.json"))
    candidate_files.extend(glob.glob("/vol*/@appcenter/guangyapan/config.json.bak"))
    candidate_files.extend([
        "/var/apps/guangyapan/var/config.json",
        "/var/apps/guangyapan/var/config.json.bak",
        "/usr/local/apps/@appdata/guangyapan/config.json",
        "/usr/local/apps/@appdata/guangyapan/config.json.bak",
        "/var/apps/guangyapan/target/config.json",
        "/usr/local/apps/@appcenter/guangyapan/config.json",
        os.path.join(os.getcwd(), "config.json").replace("\\", "/"),
    ])

    best_cand = None
    best_score = 0
    for cand in candidate_files:
        if not cand or not os.path.isfile(cand):
            continue
        try:
            if os.path.abspath(cand) == os.path.abspath(target_path):
                continue
        except Exception:
            pass
        score = get_config_score(cand)
        if score > best_score:
            best_score = score
            best_cand = cand

    if best_cand and best_score > 0:
        try:
            with open(best_cand, "r", encoding="utf-8") as f_in:
                cand_data = json.load(f_in)

            _atomic_write_json(target_path, cand_data, mode=0o600)
            _atomic_write_json(target_path + ".bak", cand_data, mode=0o600)
            print(f"[Config] 🚀 成功自动迁移并保留用户历史配置: {best_cand} -> {target_path} (评分: {best_score})")
            return target_path
        except Exception as e:
            print(f"[Config] 迁移历史配置异常: {e}")

    if not os.path.exists(target_path):
        clean_default = {
            "access_token": "",
            "refresh_token": "",
            "sub": "",
            "expires_at": 0,
            "download_dir": "",
            "port": 8998,
            "use_aria2": True,
            "max_concurrent_downloads": 3,
            "max_concurrent_uploads": 2,
            "file_page_size": 20,
            "web_password_hash": "",
            "web_session_secret": "",
            "strm_config": {
                "base_url": "",
                "output_dir": "",
                "cloud_parent_id": "",
                "cloud_folder_path": "全部文件",
                "download_subtitles": True,
                "download_metadata": False,
                "overwrite": True,
                "clean_orphans": False,
                "auto_sync_offline": True,
                "schedule_interval_min": 0,
                "use_proxy": False
            }
        }
        try:
            _atomic_write_json(target_path, clean_default, mode=0o600)
        except Exception:
            pass

    return target_path


class GuangyapanClient:
    API_BASE = "https://api.guangyapan.com"
    ACCOUNT_BASE = "https://account.guangyapan.com"
    CLIENT_ID = "aMe_SVSlkrbQXpUT"
    CLIENT_SECRET = "FNAfp5IFEfCn5MYsIUTewg"

    USER_AGENT = "GuangShanYun/1.0.0 Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.7339.41 Electron/38.0.0 Safari/537.36"

    def __init__(self, config_path: str = None):
        self._config_lock = threading.RLock()
        self._auth_lock = threading.RLock()
        self._cache_lock = threading.Lock()
        self._resolved_subfiles_cache: "OrderedDict[str, bool]" = OrderedDict()

        if not config_path or config_path == "config.json":
            self.config_path = resolve_config_path(config_path)
        else:
            self.config_path = config_path
        self.config = self._load_config()
        self.access_token = self.config.get("access_token", "")
        self.refresh_token = self.config.get("refresh_token", "")
        self.sub = self.config.get("sub", "")
        self.expires_at = self.config.get("expires_at", 0)

    def _load_config(self) -> Dict[str, Any]:
        with self._config_lock:
            for cand in (self.config_path, self.config_path + ".bak"):
                if os.path.exists(cand):
                    try:
                        with open(cand, "r", encoding="utf-8") as f:
                            data = json.load(f)
                        if isinstance(data, dict):
                            return data
                    except Exception:
                        pass
            return {}

    def _save_config(self):
        with self._config_lock:
            try:
                _atomic_write_json(self.config_path, self.config, mode=0o600)
                try:
                    _atomic_write_json(self.config_path + ".bak", self.config, mode=0o600)
                except Exception:
                    pass
            except Exception as e:
                print("Failed to save config:", e)

    def update_config(self, updates: Dict[str, Any]):
        with self._config_lock:
            self.config.update(updates)
            self._save_config()

    def is_token_expired(self) -> bool:
        if not self.access_token:
            return True
        exp = self.expires_at or 0
        if exp > 10000000000:
            exp = exp / 1000.0
        return time.time() >= (exp - 300)

    def ensure_valid_token(self):
        if not self.is_token_expired() or not self.refresh_token:
            return
        with self._auth_lock:
            if self.is_token_expired() and self.refresh_token:
                self.refresh_access_token()

    def refresh_access_token(self) -> bool:
        with self._auth_lock:
            if not self.refresh_token:
                return False
            url = f"{self.ACCOUNT_BASE}/v1/auth/token"
            headers = {
                "Content-Type": "application/json",
                "User-Agent": self.USER_AGENT
            }
            body = {
                "client_id": self.CLIENT_ID,
                "client_secret": self.CLIENT_SECRET,
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token
            }
            req = urllib.request.Request(url, headers=headers, data=json.dumps(body).encode("utf-8"))
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    new_access = data.get("access_token", "")
                    if not new_access:
                        return False
                    self.access_token = new_access
                    if data.get("refresh_token"):
                        self.refresh_token = data.get("refresh_token")
                    self.expires_at = time.time() + data.get("expires_in", 7200)

                    with self._config_lock:
                        self.config["access_token"] = self.access_token
                        self.config["refresh_token"] = self.refresh_token
                        self.config["expires_at"] = self.expires_at
                        self._save_config()
                    return True
            except Exception as e:
                print("Failed to refresh token:", e)
                return False

    def _get_headers(self) -> Dict[str, str]:
        self.ensure_valid_token()
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
            "User-Agent": self.USER_AGENT,
            "av": "1.1.0",
            "vc": "1008",
            "dt": "5"
        }

    def _post(self, path: str, body: Dict[str, Any], retry_auth: bool = True) -> Dict[str, Any]:
        url = f"{self.API_BASE}{path}" if path.startswith("/") else path
        used_token = self.access_token
        headers = self._get_headers()
        req = urllib.request.Request(url, headers=headers, data=json.dumps(body).encode("utf-8"))
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                res_bytes = resp.read().decode("utf-8")
                return json.loads(res_bytes)
        except urllib.error.HTTPError as e:
            if e.code == 401 and retry_auth and self.refresh_token:
                with self._auth_lock:
                    refreshed = (self.access_token != used_token and bool(self.access_token)) or self.refresh_access_token()
                if refreshed:
                    return self._post(path, body, retry_auth=False)
            err_text = e.read().decode("utf-8", errors="ignore")
            raise RuntimeError(f"HTTP {e.code} Error calling {path}: {err_text}")
        except Exception as e:
            raise RuntimeError(f"Error calling {path}: {e}")

    def _get(self, url: str, retry_auth: bool = True) -> Dict[str, Any]:
        used_token = self.access_token
        headers = self._get_headers()
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401 and retry_auth and self.refresh_token:
                with self._auth_lock:
                    refreshed = (self.access_token != used_token and bool(self.access_token)) or self.refresh_access_token()
                if refreshed:
                    return self._get(url, retry_auth=False)
            err_text = e.read().decode("utf-8", errors="ignore")
            raise RuntimeError(f"HTTP {e.code} Error calling {url}: {err_text}")

    @staticmethod
    def _ensure_api_ok(res: Dict[str, Any], action_desc: str = "API 请求") -> Dict[str, Any]:
        if not isinstance(res, dict):
            raise RuntimeError(f"{action_desc}返回格式异常")
        code = res.get("code")
        if code not in (0, None):
            msg = res.get("msg") or f"错误码 {code}"
            raise RuntimeError(f"{action_desc}失败: {msg} (code={code})")
        return res

    # ================= Auth & User Session =================
    def get_device_id(self) -> str:
        """Get or generate a persistent 32-char device ID for xbase account APIs."""
        with self._config_lock:
            dev_id = (self.config.get("device_id") or "").strip()
            if not dev_id or len(dev_id) < 16:
                dev_id = hashlib.md5(str(uuid.uuid4()).encode("utf-8")).hexdigest()
                self.config["device_id"] = dev_id
                self._save_config()
            return dev_id

    def _get_account_headers(self, extra_headers: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        """Build standard xbase account headers."""
        headers = {
            "Content-Type": "application/json",
            "User-Agent": self.USER_AGENT,
            "accept-language": "zh-CN",
            "x-client-id": self.CLIENT_ID,
            "x-sdk-version": "0.2.1",
            "x-protocol-version": "301",
            "x-platform-version": "0",
            "x-device-id": self.get_device_id(),
            "x-device-name": "fnOS-NAS",
            "x-device-model": "PC"
        }
        if extra_headers:
            headers.update(extra_headers)
        return headers

    def _parse_account_error(self, err_bytes: bytes, status_code: int) -> str:
        """Extract localized Chinese error message from xbase account error payload."""
        try:
            err_data = json.loads(err_bytes.decode("utf-8", errors="ignore"))
            details = err_data.get("details")
            if isinstance(details, list):
                for item in details:
                    if isinstance(item, dict) and item.get("message"):
                        msg = str(item.get("message")).strip()
                        if msg:
                            if "too frequent" in msg.lower():
                                return "操作过于频繁，请稍后再试"
                            return msg
            desc = str(err_data.get("error_description") or err_data.get("error") or "").strip()
            if desc:
                lower = desc.lower()
                if "too frequent" in lower:
                    return "操作过于频繁，请稍后再试"
                if "verification_code" in lower or "invalid verification" in lower or "code is invalid" in lower:
                    return "短信验证码错误或已过期"
                if "captcha_required" in lower or "captcha_invalid" in lower:
                    return "触发安全验证，请稍后重试或使用扫码登录"
                return desc
        except Exception:
            pass
        return f"请求失败 (HTTP {status_code})"

    def _get_captcha_token(self, action: str, meta: Optional[Dict[str, Any]] = None) -> str:
        """Initialize xbase shield captcha token (/v1/shield/captcha/init)."""
        url = f"{self.ACCOUNT_BASE}/v1/shield/captcha/init"
        body = {
            "client_id": self.CLIENT_ID,
            "action": action,
            "device_id": self.get_device_id(),
            "meta": meta or {}
        }
        req = urllib.request.Request(
            url,
            headers=self._get_account_headers(),
            data=json.dumps(body).encode("utf-8")
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            token = data.get("captcha_token") or ""
            if not token and data.get("url"):
                raise RuntimeError("当前网络环境触发滑块安全验证，请使用扫码登录或稍后再试")
            return token

    def send_sms_code(self, phone: str, phone_prefix: str = "+86") -> Dict[str, Any]:
        """Send SMS verification code for phone login (/v1/auth/verification)."""
        clean_phone = re.sub(r"\D", "", str(phone or ""))
        if not re.match(r"^1\d{10}$", clean_phone):
            return {"status": "failed", "error": "请输入正确的 11 位手机号码"}

        prefix = (phone_prefix or "+86").strip()
        if not prefix.startswith("+"):
            prefix = "+" + prefix
        formatted_phone = f"{prefix} {clean_phone}"

        try:
            captcha_token = self._get_captcha_token(
                "POST:/v1/auth/verification",
                {"phone_number": formatted_phone}
            )
            url = f"{self.ACCOUNT_BASE}/v1/auth/verification"
            headers = self._get_account_headers({"x-captcha-token": captcha_token} if captcha_token else None)
            body = {
                "client_id": self.CLIENT_ID,
                "phone_number": formatted_phone,
                "target": "ANY",
                "usage": "SIGN_IN",
                "selected_channel": "VERIFICATION_PHONE"
            }
            req = urllib.request.Request(url, headers=headers, data=json.dumps(body).encode("utf-8"))
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                verification_id = data.get("verification_id", "")
                if not verification_id:
                    return {"status": "failed", "error": "未获取到验证码会话 ID，请稍后重试"}
                return {
                    "status": "success",
                    "verification_id": verification_id,
                    "is_user": bool(data.get("is_user", True))
                }
        except urllib.error.HTTPError as e:
            err_msg = self._parse_account_error(e.read(), e.code)
            return {"status": "failed", "error": err_msg}
        except Exception as e:
            return {"status": "failed", "error": str(e)}

    def login_with_sms_code(
        self,
        phone: str,
        verification_code: str,
        verification_id: str,
        is_user: bool = True,
        phone_prefix: str = "+86"
    ) -> Dict[str, Any]:
        """Verify SMS code and sign in or sign up."""
        clean_phone = re.sub(r"\D", "", str(phone or ""))
        clean_code = re.sub(r"\D", "", str(verification_code or ""))
        ver_id = str(verification_id or "").strip()

        if not re.match(r"^1\d{10}$", clean_phone):
            return {"status": "failed", "error": "请输入正确的 11 位手机号码"}
        if not ver_id:
            return {"status": "failed", "error": "请先获取短信验证码"}
        if not clean_code:
            return {"status": "failed", "error": "请输入短信验证码"}

        prefix = (phone_prefix or "+86").strip()
        if not prefix.startswith("+"):
            prefix = "+" + prefix
        formatted_phone = f"{prefix} {clean_phone}"

        try:
            verify_url = f"{self.ACCOUNT_BASE}/v1/auth/verification/verify"
            verify_body = {
                "client_id": self.CLIENT_ID,
                "verification_code": clean_code,
                "verification_id": ver_id
            }
            verify_req = urllib.request.Request(
                verify_url,
                headers=self._get_account_headers(),
                data=json.dumps(verify_body).encode("utf-8")
            )
            with urllib.request.urlopen(verify_req, timeout=10) as resp:
                verify_data = json.loads(resp.read().decode("utf-8"))
                verification_token = verify_data.get("verification_token", "")

            if not verification_token:
                return {"status": "failed", "error": "验证码校验失败，请重新获取验证码"}

            if is_user:
                captcha_token = self._get_captcha_token(
                    "POST:/v1/auth/signin",
                    {"phone_number": formatted_phone}
                )
                auth_url = f"{self.ACCOUNT_BASE}/v1/auth/signin"
                auth_headers = self._get_account_headers({"x-captcha-token": captcha_token} if captcha_token else None)
                auth_body = {
                    "client_id": self.CLIENT_ID,
                    "username": formatted_phone,
                    "verification_code": clean_code,
                    "verification_token": verification_token
                }
            else:
                auth_url = f"{self.ACCOUNT_BASE}/v1/auth/signup"
                auth_headers = self._get_account_headers()
                auth_body = {
                    "client_id": self.CLIENT_ID,
                    "client_secret": self.CLIENT_SECRET,
                    "phone_number": formatted_phone,
                    "verification_code": clean_code,
                    "verification_token": verification_token
                }

            auth_req = urllib.request.Request(
                auth_url,
                headers=auth_headers,
                data=json.dumps(auth_body).encode("utf-8")
            )
            with urllib.request.urlopen(auth_req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                with self._auth_lock, self._config_lock:
                    self.access_token = data.get("access_token", "")
                    if "refresh_token" in data:
                        self.refresh_token = data.get("refresh_token")
                    self.sub = data.get("sub", "")
                    self.expires_at = time.time() + data.get("expires_in", 7200)

                    self.config["access_token"] = self.access_token
                    self.config["refresh_token"] = self.refresh_token
                    self.config["sub"] = self.sub
                    self.config["expires_at"] = self.expires_at
                    self._save_config()

                profile = {}
                try:
                    profile = self.get_user_profile()
                except Exception:
                    pass
                return {"status": "success", "user": profile}
        except urllib.error.HTTPError as e:
            err_msg = self._parse_account_error(e.read(), e.code)
            return {"status": "failed", "error": err_msg}
        except Exception as e:
            return {"status": "failed", "error": str(e)}

    def create_device_authorization(self) -> Dict[str, Any]:
        """RFC 8628 OAuth 2.0 Device Authorization Grant (Official QR Login)."""
        url = f"{self.ACCOUNT_BASE}/v1/auth/device/code"
        headers = {
            "Content-Type": "application/json",
            "User-Agent": self.USER_AGENT
        }
        body = {"client_id": self.CLIENT_ID}
        req = urllib.request.Request(url, headers=headers, data=json.dumps(body).encode("utf-8"))
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                err_data = json.loads(e.read().decode("utf-8"))
                return {"error": err_data.get("error_description") or err_data.get("error") or str(e)}
            except Exception:
                return {"error": f"HTTP {e.code}"}
        except Exception as e:
            return {"error": str(e)}

    def poll_device_token(self, device_code: str) -> Dict[str, Any]:
        """Poll OAuth token for device code."""
        url = f"{self.ACCOUNT_BASE}/v1/auth/token"
        headers = {
            "Content-Type": "application/json",
            "User-Agent": self.USER_AGENT
        }
        body = {
            "client_id": self.CLIENT_ID,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": device_code
        }
        req = urllib.request.Request(url, headers=headers, data=json.dumps(body).encode("utf-8"))
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                with self._auth_lock, self._config_lock:
                    self.access_token = data.get("access_token", "")
                    if "refresh_token" in data:
                        self.refresh_token = data.get("refresh_token")
                    self.sub = data.get("sub", "")
                    self.expires_at = time.time() + data.get("expires_in", 7200)

                    self.config["access_token"] = self.access_token
                    self.config["refresh_token"] = self.refresh_token
                    self.config["sub"] = self.sub
                    self.config["expires_at"] = self.expires_at
                    self._save_config()

                profile = {}
                try:
                    profile = self.get_user_profile()
                except Exception:
                    pass
                return {"status": "success", "user": profile}
        except urllib.error.HTTPError as e:
            try:
                err_data = json.loads(e.read().decode("utf-8"))
                err_type = err_data.get("error", "")
                if err_type == "authorization_pending":
                    return {"status": "pending"}
                elif err_type == "slow_down":
                    return {"status": "slow_down"}
                elif err_type == "expired_token":
                    return {"status": "expired", "error": "二维码已过期，请点击刷新"}
                elif err_type == "access_denied":
                    return {"status": "denied", "error": "用户已取消或拒绝授权"}
                else:
                    return {"status": "failed", "error": err_data.get("error_description") or err_type}
            except Exception:
                return {"status": "failed", "error": f"HTTP {e.code}"}
        except Exception as e:
            return {"status": "failed", "error": str(e)}

    def login_with_tokens(self, access_token: str, refresh_token: str = "") -> Dict[str, Any]:
        """Direct login via Access Token and Refresh Token."""
        with self._auth_lock, self._config_lock:
            old_state = (self.access_token, self.refresh_token, self.expires_at)
            self.access_token = access_token.strip()
            self.refresh_token = refresh_token.strip()
            self.expires_at = time.time() + 7200
            try:
                profile = self._get(f"{self.ACCOUNT_BASE}/v1/user/me")
                if not isinstance(profile, dict) or not (profile.get("name") or profile.get("nickname") or profile.get("sub")):
                    raise RuntimeError("未能获取有效账号信息")
                profile["is_logged_in"] = True
                self.config["access_token"] = self.access_token
                self.config["refresh_token"] = self.refresh_token
                self.config["expires_at"] = self.expires_at
                self._save_config()
                return {"status": "success", "user": profile}
            except Exception as e:
                self.access_token, self.refresh_token, self.expires_at = old_state
                return {"status": "failed", "error": f"Token 验证失败: {e}"}

    def logout(self) -> bool:
        """Sign out and clear session credentials."""
        with self._auth_lock, self._config_lock:
            self.access_token = ""
            self.refresh_token = ""
            self.sub = ""
            self.expires_at = 0
            self.config["access_token"] = ""
            self.config["refresh_token"] = ""
            self.config["sub"] = ""
            self.config["expires_at"] = 0
            self._save_config()
        return True

    # ================= User Information =================
    def get_user_profile(self) -> Dict[str, Any]:
        """Get current user account information."""
        if not self.access_token:
            return {"is_logged_in": False, "name": "未登录", "nickname": "未登录"}
        try:
            res = self._get(f"{self.ACCOUNT_BASE}/v1/user/me")
            if isinstance(res, dict):
                res["is_logged_in"] = True
            return res
        except Exception:
            return {"is_logged_in": False, "name": "未登录", "nickname": "未登录"}

    def get_user_assets(self) -> Dict[str, Any]:
        """Get user storage quota, VIP status, and assets."""
        if not self.access_token:
            return {"code": -1, "msg": "未登录", "data": {}}
        try:
            return self._post("/assets/v1/get_assets", {})
        except Exception:
            return {"code": -1, "msg": "获取资产失败", "data": {}}

    # ================= File & Folder Operations =================
    def list_files(self, parent_id: str = "", page: int = 0, page_size: int = 100, order_by: int = 3, sort_type: int = 1) -> Dict[str, Any]:
        """
        List files in parent_id.
        order_by: 0: NAME, 1: SIZE, 2: CTIME, 3: UTIME
        sort_type: 0: ASC, 1: DESC
        """
        body = {
            "parentId": parent_id or "",
            "page": page,
            "pageSize": page_size,
            "orderBy": order_by,
            "sortType": sort_type
        }
        res = self._post("/userres/v1/file/get_file_list", body)
        self._ensure_api_ok(res, "读取网盘目录")
        return res.get("data") or {}

    def list_all_files(self, parent_id: str = "", page_size: int = 100, order_by: int = 3, sort_type: int = 1, max_pages: int = 500) -> List[Dict[str, Any]]:
        """
        Fetch all files and folders in parent_id across pages, with deduplication guard.
        Raises RuntimeError if an underlying API call fails so callers (e.g. STRM orphan cleanup)
        never mistake a transient failure for an empty folder.
        """
        all_items: List[Dict[str, Any]] = []
        seen_ids = set()
        page = 0
        while page < max_pages:
            data = self.list_files(parent_id=parent_id, page=page, page_size=page_size, order_by=order_by, sort_type=sort_type)
            items = data.get("list") or []
            if not items:
                break
            new_count = 0
            for item in items:
                fid = item.get("fileId")
                if fid and fid not in seen_ids:
                    seen_ids.add(fid)
                    all_items.append(item)
                    new_count += 1
            total = data.get("total") or data.get("totalCount") or 0
            if new_count == 0 or (total and len(all_items) >= total) or (not total and len(items) < page_size):
                break
            page += 1
        return all_items

    def create_folder(self, name: str, parent_id: str = "") -> Dict[str, Any]:
        folder_name = (name or "").strip()
        if not folder_name:
            return {"code": 400, "msg": "文件夹名称不能为空"}
        body = {
            "dirName": folder_name,
            "name": folder_name,
            "parentId": parent_id or ""
        }
        return self._post("/userres/v1/file/create_dir", body)

    def list_folder_children_map(self, parent_id: str = "") -> Tuple[Dict[str, str], Dict[str, int]]:
        """
        List all children under parent_id, returning:
        (folders_map: {folder_name: file_id}, files_map: {file_name: file_size_in_bytes})
        """
        folders_map: Dict[str, str] = {}
        files_map: Dict[str, int] = {}
        try:
            items = self.list_all_files(parent_id=parent_id)
            for item in items:
                fname = (item.get("name") or item.get("fileName") or "").strip()
                if not fname:
                    continue
                fid = item.get("fileId") or ""
                is_dir = (item.get("resType") == 2 or bool(item.get("isDir")))
                if is_dir:
                    folders_map[fname] = fid
                else:
                    size_val = item.get("size") if item.get("size") is not None else item.get("fileSize", 0)
                    try:
                        files_map[fname] = int(size_val)
                    except (ValueError, TypeError):
                        files_map[fname] = 0
        except Exception as e:
            print(f"[Client] list_folder_children_map failed for parent_id='{parent_id}': {e}")
        return folders_map, files_map

    def get_or_create_folder(self, name: str, parent_id: str = "", existing_folders: Optional[Dict[str, str]] = None) -> str:
        """
        Idempotent directory getter or creator.
        If the folder already exists under parent_id, returns its fileId.
        Otherwise creates it and returns its new fileId.
        """
        folder_name = (name or "").strip()
        if not folder_name:
            return parent_id or ""

        if existing_folders is not None:
            if folder_name in existing_folders:
                return existing_folders[folder_name]
        else:
            subfolders, _ = self.list_folder_children_map(parent_id=parent_id)
            if folder_name in subfolders:
                return subfolders[folder_name]

        res = self.create_folder(folder_name, parent_id=parent_id)
        data = res.get("data")
        new_fid = data.get("fileId") if isinstance(data, dict) else (data if isinstance(data, str) else None)
        if not new_fid or res.get("code") != 0:
            time.sleep(0.3)
            subfolders_retry, _ = self.list_folder_children_map(parent_id=parent_id)
            if folder_name in subfolders_retry:
                new_fid = subfolders_retry[folder_name]
            else:
                err_msg = res.get("msg") or f"创建文件夹失败 (code: {res.get('code')})"
                raise RuntimeError(err_msg)

        if existing_folders is not None and new_fid:
            existing_folders[folder_name] = new_fid
        return new_fid

    def delete_file(self, file_id: str) -> Dict[str, Any]:
        """Delete file(s) or folder(s) and poll asynchronous task completion."""
        file_ids = [file_id] if isinstance(file_id, str) else list(file_id)
        res = self._post("/userres/v1/file/delete_file", {"fileIds": file_ids})
        if res.get("code") != 0 and res.get("code") is not None:
            raise RuntimeError(res.get("msg") or f"删除失败 (错误码: {res.get('code')})")

        task_id = (res.get("data") or {}).get("taskId")
        if task_id:
            for _ in range(16):
                time.sleep(0.5)
                try:
                    st_res = self._post("/userres/v1/get_task_status", {"taskId": task_id})
                    st_data = st_res.get("data") or {}
                    status = st_data.get("status")
                    if status == 2:
                        break
                    elif status == 3:
                        detail = st_data.get("detail") or {}
                        raise RuntimeError(detail.get("msg") or "删除任务执行失败")
                except RuntimeError:
                    raise
                except Exception as e:
                    print("Error polling delete task status:", e)
                    break

        return res

    def rename_file(self, file_id: str, new_name: str) -> Dict[str, Any]:
        return self._post("/userres/v1/file/rename", {"fileId": file_id, "name": new_name})

    # ================= Recycle Bin (Trash) =================
    def get_trash_list(self, page: int = 0, page_size: int = 100, order_by: int = 12, sort_type: int = 1) -> Dict[str, Any]:
        payload = {
            "dirType": 4,
            "page": page,
            "pageSize": page_size,
            "orderBy": order_by,
            "sortType": sort_type
        }
        res = self._post("/userres/v1/file/get_file_list", payload)
        self._ensure_api_ok(res, "读取回收站")
        return res.get("data") or {}

    def restore_trash_files(self, file_ids) -> Dict[str, Any]:
        ids = [file_ids] if isinstance(file_ids, str) else list(file_ids)
        res = self._post("/userres/v1/file/recycle_file", {"fileIds": ids})
        self._ensure_api_ok(res, "还原回收站文件")
        task_id = (res.get("data") or {}).get("taskId")
        if task_id:
            for _ in range(16):
                time.sleep(0.5)
                try:
                    st_res = self._post("/userres/v1/get_task_status", {"taskId": task_id})
                    st_data = st_res.get("data") or {}
                    status = st_data.get("status")
                    if status in (2, 3):
                        break
                except Exception:
                    break
        return res

    def delete_trash_files(self, file_ids) -> Dict[str, Any]:
        return self.delete_file(file_ids)

    def clear_recycle_bin(self) -> Dict[str, Any]:
        res = self._post("/userres/v1/file/clear_recycle_bin", {})
        self._ensure_api_ok(res, "清空回收站")
        task_id = (res.get("data") or {}).get("taskId")
        if task_id:
            for _ in range(20):
                time.sleep(0.5)
                try:
                    st_res = self._post("/userres/v1/get_task_status", {"taskId": task_id})
                    st_data = st_res.get("data") or {}
                    status = st_data.get("status")
                    if status in (2, 3):
                        break
                except Exception:
                    break
        return res

    # ================= Download =================
    def get_download_url(self, file_id: str) -> Dict[str, Any]:
        res = self._post("/userres/v1/get_res_download_url", {"fileId": file_id})
        self._ensure_api_ok(res, "获取下载直链")
        return res.get("data") or {}

    # ================= Cloud Add (Magnet & BT) =================
    @staticmethod
    def _extract_btih(url: str) -> str:
        m = re.search(r"urn:btih:([A-Za-z0-9]{32,40})", url or "", re.I)
        return m.group(1).upper() if m else ""

    def _put_subfiles_cache(self, key: str, val: bool):
        if not key:
            return
        with self._cache_lock:
            self._resolved_subfiles_cache[key] = val
            self._resolved_subfiles_cache.move_to_end(key)
            while len(self._resolved_subfiles_cache) > 512:
                self._resolved_subfiles_cache.popitem(last=False)

    def _get_subfiles_cache(self, key: str) -> Optional[bool]:
        if not key:
            return None
        with self._cache_lock:
            return self._resolved_subfiles_cache.get(key)

    def _record_resolved_subfiles(self, url: str, data: Dict[str, Any]) -> bool:
        bt_info = (data or {}).get("btResInfo") or {}
        has_subfiles = bool(bt_info.get("subfilesNum") and bt_info.get("subfiles"))
        if url:
            self._put_subfiles_cache(url.strip(), has_subfiles)
            ih = self._extract_btih(url)
            if ih:
                self._put_subfiles_cache(ih, has_subfiles)
        if bt_info.get("infoHash"):
            self._put_subfiles_cache(str(bt_info["infoHash"]).upper(), has_subfiles)
        return has_subfiles

    def resolve_res(self, url: str) -> Dict[str, Any]:
        clean_url = (url or "").strip()
        res = self._post("/cloudcollection/v1/resolve_res", {"url": clean_url})
        self._ensure_api_ok(res, "解析离线链接")
        data = res.get("data") or {}
        self._record_resolved_subfiles(clean_url, data)
        return data

    def cloud_add_magnet(self, magnet_url: str, parent_id: str = "", file_indexes: Optional[List[int]] = None, new_name: Optional[str] = None) -> Dict[str, Any]:
        clean_url = (magnet_url or "").strip()
        if file_indexes is not None:
            ih = self._extract_btih(clean_url)
            has_subfiles = self._get_subfiles_cache(clean_url)
            if has_subfiles is None and ih:
                has_subfiles = self._get_subfiles_cache(ih)
            if has_subfiles is None:
                try:
                    resolved_data = self.resolve_res(clean_url)
                    has_subfiles = self._record_resolved_subfiles(clean_url, resolved_data)
                except Exception:
                    has_subfiles = True
            if not has_subfiles:
                file_indexes = None

        body = {
            "url": clean_url,
            "parentId": parent_id or ""
        }
        if file_indexes is not None:
            body["fileIndexes"] = file_indexes
        if new_name:
            body["newName"] = new_name
        return self._post("/cloudcollection/v1/create_task", body)

    def resolve_torrent(self, torrent_bytes: bytes, filename: str = "task.torrent", retry_auth: bool = True) -> Dict[str, Any]:
        safe_fn = re.sub(r'["\r\n\\]', "_", filename or "task.torrent")
        boundary = "----WebKitFormBoundaryGuangyaFnOS" + uuid.uuid4().hex[:12]
        used_token = self.access_token
        headers = self._get_headers()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"

        body_parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="torrent"; filename="{safe_fn}"\r\nContent-Type: application/x-bittorrent\r\n\r\n'.encode("utf-8"),
            torrent_bytes,
            f"\r\n--{boundary}--\r\n".encode("utf-8")
        ]
        data = b"".join(body_parts)

        url = f"{self.API_BASE}/cloudcollection/v1/resolve_torrent"
        req = urllib.request.Request(url, headers=headers, data=data)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                self._ensure_api_ok(res, "解析种子文件")
                res_data = res.get("data") or {}
                self._record_resolved_subfiles("", res_data)
                return res_data
        except urllib.error.HTTPError as e:
            if e.code == 401 and retry_auth and self.refresh_token:
                with self._auth_lock:
                    refreshed = (self.access_token != used_token and bool(self.access_token)) or self.refresh_access_token()
                if refreshed:
                    return self.resolve_torrent(torrent_bytes, filename=safe_fn, retry_auth=False)
            err_text = e.read().decode("utf-8", errors="ignore")
            raise RuntimeError(f"HTTP {e.code} Error resolving torrent: {err_text}")

    def cloud_add_torrent(self, torrent_bytes: bytes, filename: str = "task.torrent", parent_id: str = "", file_indexes: Optional[List[int]] = None, new_name: Optional[str] = None) -> Dict[str, Any]:
        resolved = self.resolve_torrent(torrent_bytes, filename)
        bt_info = resolved.get("btResInfo", {})
        info_hash = bt_info.get("infoHash")
        if not info_hash:
            raise RuntimeError(f"Failed to resolve torrent: {resolved}")

        has_subfiles = bool(bt_info.get("subfilesNum") and bt_info.get("subfiles"))
        magnet_url = f"magnet:?xt=urn:btih:{info_hash}"
        body = {
            "url": magnet_url,
            "parentId": parent_id or ""
        }
        if file_indexes is not None and has_subfiles:
            body["fileIndexes"] = file_indexes
        if new_name:
            body["newName"] = new_name
        elif bt_info.get("title") or bt_info.get("fileName"):
            body["newName"] = bt_info.get("title") or bt_info.get("fileName")

        return self._post("/cloudcollection/v1/create_task", body)

    def list_cloud_tasks(self, page: int = 0, page_size: int = 20, type_filter: int = 0) -> Dict[str, Any]:
        body = {
            "page": page,
            "pageSize": page_size,
            "type": type_filter
        }
        res = self._post("/cloudcollection/v1/list_task", body)
        self._ensure_api_ok(res, "读取云端离线任务")
        return res.get("data") or {}

    def delete_cloud_task(self, task_id: str, delete_file: bool = False) -> Dict[str, Any]:
        return self._post("/cloudcollection/v2/delete_task", {
            "taskIds": [task_id],
            "deleteFile": bool(delete_file)
        })

    def retry_cloud_task(self, task_id: str) -> Dict[str, Any]:
        return self._post("/cloudcollection/v2/retry_task", {
            "taskIds": [task_id]
        })

    def pause_cloud_task(self, task_id: str) -> Dict[str, Any]:
        return self._post("/cloudcollection/v2/pause_task", {
            "taskIds": [task_id]
        })

    # ================= Upload (Instant & Object Storage) =================
    def upload_file(
        self,
        file_path: str,
        parent_id: str = "",
        custom_name: Optional[str] = None,
        progress_callback=None,
        cancel_event=None
    ) -> Dict[str, Any]:
        """
        Upload file to Guangyapan with single-pass hashing and instant cancellation:
        1. Single-pass calculate MD5 + GCID + CID
        2. Request upload token (/userres/v2/get_res_center_token with capacity: 30)
        3. Attempt flash upload (秒传)
        4. If not hit, upload directly via Aliyun OSS2 SDK
        5. Poll task completion until fileId is returned
        """
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"File not found: {file_path}")
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("上传任务已取消")

        file_name = custom_name or os.path.basename(file_path)

        def _hash_prog(done_b: int, total_b: int):
            if progress_callback and total_b > 0:
                pct = int((done_b / total_b) * 15)
                progress_callback({"stage": "hashing", "percent": pct, "file": file_name, "hashed": done_b, "total": total_b})

        hashes = calculate_all_hashes(file_path, cancel_event=cancel_event, progress_callback=_hash_prog)
        file_size = hashes["fileSize"]
        file_md5 = hashes["md5"]

        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("上传任务已取消")

        if progress_callback:
            progress_callback({"stage": "hash_ready", "percent": 15, "file": file_name})

        # 1. Get upload token (capacity 30 = 2|4|8|16)
        token_body = {
            "capacity": 30,
            "name": file_name,
            "parentId": parent_id or "",
            "res": {
                "fileSize": file_size,
                "md5": file_md5
            }
        }
        token_res = self._post("/userres/v2/get_res_center_token", token_body)
        token_data = token_res.get("data") or {}

        # If instant upload code 156 returned directly
        if token_res.get("code") == 156:
            if progress_callback:
                progress_callback({"stage": "completed", "percent": 100, "file": file_name, "instant": True})
            return {"fileId": token_data.get("fileId"), "instant": True}

        task_id = token_data.get("taskId")
        if not task_id:
            raise RuntimeError(f"Failed to get upload token: {token_res}")

        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("上传任务已取消")

        # 2. Check Flash Upload (秒传)
        flash_body = {
            "taskId": task_id,
            "gcid": hashes["gcid"],
            "cid": hashes["cid"]
        }
        flash_res = self._post("/userres/v1/check_can_flash_upload", flash_body)
        flash_data = flash_res.get("data") or {}
        if flash_data.get("canFlashUpload"):
            if progress_callback:
                progress_callback({"stage": "completed", "percent": 100, "file": file_name, "instant": True})
            return self._poll_uploaded_file(task_id, file_size, cancel_event=cancel_event)

        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("上传任务已取消")

        # 3. Direct Upload via OSS (Provider 1 = Aliyun OSS)
        provider = token_data.get("provider")
        if provider == 1:
            try:
                import oss2
                creds = token_data.get("creds", {})
                auth = oss2.StsAuth(creds["accessKeyID"], creds["secretAccessKey"], creds["sessionToken"])
                endpoint = token_data.get("fullEndPoint") or f"https://{token_data['bucketName']}.{token_data['endPoint']}"
                bucket = oss2.Bucket(auth, endpoint, token_data["bucketName"], is_cname=True)

                def oss_progress(consumed_bytes, total_bytes):
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("上传任务已取消")
                    if progress_callback and total_bytes:
                        pct = int((consumed_bytes / total_bytes) * 100)
                        progress_callback({"stage": "uploading", "percent": pct, "file": file_name, "uploaded": consumed_bytes, "total": total_bytes})

                if file_size > 50 * 1024 * 1024:
                    try:
                        oss2.resumable_upload(bucket, token_data["objectPath"], file_path, progress_callback=oss_progress, num_threads=2)
                    except InterruptedError:
                        raise
                    except Exception:
                        if cancel_event is not None and cancel_event.is_set():
                            raise InterruptedError("上传任务已取消")
                        with open(file_path, "rb") as f:
                            bucket.put_object(token_data["objectPath"], f, progress_callback=oss_progress)
                else:
                    with open(file_path, "rb") as f:
                        bucket.put_object(token_data["objectPath"], f, progress_callback=oss_progress)

            except ImportError:
                raise RuntimeError("检测到未安装阿里云 OSS SDK (oss2)。非秒传文件需要物理上传至对象存储，请在 NAS 终端执行: pip install oss2 -i https://pypi.tuna.tsinghua.edu.cn/simple --break-system-packages")
        else:
            raise NotImplementedError(f"Unsupported storage provider: {provider}")

        # 4. Poll completion
        if progress_callback:
            progress_callback({"stage": "verifying", "percent": 99, "file": file_name})

        return self._poll_uploaded_file(task_id, file_size, cancel_event=cancel_event)

    def _poll_uploaded_file(self, task_id: str, uploaded_size: int, max_attempts: int = 30, cancel_event=None) -> Dict[str, Any]:
        for _ in range(max_attempts):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("上传任务已取消")
            time.sleep(1)
            res = self._post("/userres/v1/file/get_info_by_task_id", {"taskId": task_id})
            data = res.get("data")
            if data and data.get("fileId"):
                return data
            if res.get("code") == 147:
                continue
            if res.get("code") and res.get("code") != 0:
                raise RuntimeError(f"Upload verification failed with code {res.get('code')}: {res.get('msg')}")
        raise TimeoutError(f"Timed out polling upload completion for task {task_id}")
