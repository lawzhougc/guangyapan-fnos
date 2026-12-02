import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VERSION = "1.2.8"


def _write_lf_text(dst_path: str, text: str):
    os.makedirs(os.path.dirname(dst_path), exist_ok=True)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    with open(dst_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(normalized)


def _copy_lf_text_file(src_path: str, dst_path: str):
    with open(src_path, "r", encoding="utf-8") as f:
        _write_lf_text(dst_path, f.read())


def _read_repo_changelog() -> str:
    manifest_path = os.path.join(BASE_DIR, "manifest")
    if os.path.exists(manifest_path):
        with open(manifest_path, "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("changelog="):
                    val = line.split("=", 1)[1].strip()
                    if val.startswith('"') and val.endswith('"'):
                        return val[1:-1]
                    return val
    return f"{VERSION}: 稳定性、并发安全与 Web 访问密码增强版本。"


def build_package(target_arch="x86_64"):
    is_arm = target_arch.lower() in ("arm", "arm64", "aarch64")
    arch_tag = "arm" if is_arm else "x86_64"
    platform_val = "arm" if is_arm else "x86"
    arch_val = "arm64 aarch64 arm" if is_arm else "x86_64"

    build_dir = os.path.join(BASE_DIR, f"build_fpk_tmp_{arch_tag}")
    output_fpk = os.path.join(BASE_DIR, f"guangyapan-{VERSION}-{arch_tag}.fpk")

    if os.path.exists(build_dir):
        shutil.rmtree(build_dir)
    os.makedirs(build_dir, exist_ok=True)

    print("\n==========================================")
    print(f"Building Guangyapan FPK for [{arch_tag.upper()}] ...")
    print(f"Platform: {platform_val}, Arch: {arch_val}")
    print(f"Output: {output_fpk}")
    print("==========================================")

    # 1. Prepare files for app.tgz (the installed payload)
    app_payload_dir = os.path.join(build_dir, "app_payload")
    os.makedirs(os.path.join(app_payload_dir, "ui", "images"), exist_ok=True)
    os.makedirs(os.path.join(app_payload_dir, "guangyapan"), exist_ok=True)

    # Copy python sources (normalized to LF for Linux execution)
    for py_file in ["client.py", "downloader.py", "hash_utils.py", "web_server.py", "__init__.py"]:
        src = os.path.join(BASE_DIR, "guangyapan", py_file)
        dst = os.path.join(app_payload_dir, "guangyapan", py_file)
        _copy_lf_text_file(src, dst)

    # Copy official icon and favicon to payload
    official_icon = os.path.join(BASE_DIR, "icon.png")
    if not os.path.exists(official_icon):
        official_icon = os.path.join(BASE_DIR, "guangyapan_real_icon_256.png")

    shutil.copy2(official_icon, os.path.join(app_payload_dir, "icon.png"))
    shutil.copy2(official_icon, os.path.join(app_payload_dir, "guangyapan", "icon.png"))

    if os.path.exists(os.path.join(BASE_DIR, "favicon.ico")):
        shutil.copy2(os.path.join(BASE_DIR, "favicon.ico"), os.path.join(app_payload_dir, "favicon.ico"))

    # Copy qrcode.min.js to payload
    if os.path.exists(os.path.join(BASE_DIR, "qrcode.min.js")):
        shutil.copy2(os.path.join(BASE_DIR, "qrcode.min.js"), os.path.join(app_payload_dir, "qrcode.min.js"))
        shutil.copy2(os.path.join(BASE_DIR, "qrcode.min.js"), os.path.join(app_payload_dir, "guangyapan", "qrcode.min.js"))

    # Copy official brand SVGs & empty state illustration
    for asset_name in ["empty.png", "brand_guangya_txt.svg", "brand_logo_text.png"]:
        src_asset = os.path.join(BASE_DIR, "guangyapan", asset_name)
        if os.path.exists(src_asset):
            shutil.copy2(src_asset, os.path.join(app_payload_dir, asset_name))
            shutil.copy2(src_asset, os.path.join(app_payload_dir, "guangyapan", asset_name))

    # Copy cli.py & main.py directly from repo root (single source of truth)
    for root_py in ["cli.py", "main.py"]:
        src_py = os.path.join(BASE_DIR, root_py)
        if os.path.exists(src_py):
            _copy_lf_text_file(src_py, os.path.join(app_payload_dir, root_py))

    # Copy pristine config.example.json directly from repo (never bundle config.json)
    repo_cfg_example = os.path.join(BASE_DIR, "config.example.json")
    if os.path.exists(repo_cfg_example):
        with open(repo_cfg_example, "r", encoding="utf-8") as f:
            clean_config = json.load(f)
        # Safety check: guarantee template has no tokens or secrets
        for secret_key in ("access_token", "refresh_token", "sub", "web_password_hash", "web_session_secret"):
            if secret_key in clean_config:
                clean_config[secret_key] = ""
        _write_lf_text(
            os.path.join(app_payload_dir, "config.example.json"),
            json.dumps(clean_config, indent=2, ensure_ascii=False) + "\n",
        )

    if os.path.exists(os.path.join(app_payload_dir, "config.json")):
        os.remove(os.path.join(app_payload_dir, "config.json"))

    # Copy UI images (all sizes from official icon)
    for size in [16, 32, 48, 64, 128, 256, 512]:
        src = os.path.join(BASE_DIR, f"icon-{size}.png")
        if not os.path.exists(src):
            src = official_icon
        shutil.copy2(src, os.path.join(app_payload_dir, "ui", "images", f"{size}.png"))
        shutil.copy2(src, os.path.join(app_payload_dir, "ui", "images", f"icon_{size}.png"))
        shutil.copy2(src, os.path.join(app_payload_dir, "ui", "images", f"icon-{size}.png"))

    # Special icon_{0}.png and {0}.png
    for special_name in ["icon_{0}.png", "{0}.png", "icon-{0}.png", "0.png", "icon_0.png", "icon.png"]:
        shutil.copy2(official_icon, os.path.join(app_payload_dir, "ui", "images", special_name))

    # Copy UI config from repo ui/config
    repo_ui_config = os.path.join(BASE_DIR, "ui", "config")
    _copy_lf_text_file(repo_ui_config, os.path.join(app_payload_dir, "ui", "config"))

    # Pack app.tgz
    app_tgz_path = os.path.join(build_dir, "app.tgz")
    with tarfile.open(app_tgz_path, "w:gz") as tar:
        for root, _dirs, files in os.walk(app_payload_dir):
            for fname in files:
                full_path = os.path.join(root, fname)
                rel_path = os.path.relpath(full_path, app_payload_dir).replace("\\", "/")
                ti = tar.gettarinfo(full_path, arcname=rel_path)
                ti.uid = 0
                ti.gid = 0
                ti.uname = "root"
                ti.gname = "root"
                ti.mode = 0o755 if (fname.endswith(".py") or fname.endswith(".sh") or fname == "main.py") else 0o644
                with open(full_path, "rb") as fp:
                    tar.addfile(ti, fp)

    print("Packed app.tgz successfully, size:", os.path.getsize(app_tgz_path))

    # 2. Prepare outer package files
    pkg_root = os.path.join(build_dir, "pkg_root")
    os.makedirs(os.path.join(pkg_root, "config"), exist_ok=True)
    os.makedirs(os.path.join(pkg_root, "cmd"), exist_ok=True)

    changelog_text = _read_repo_changelog()
    manifest_content = f"""appname="guangyapan"
version="{VERSION}"
desc="光鸭网盘 fnOS 专用版，支持上传完整文件夹（NAS直传与本机电脑流水线双模）、单文件高速上传下载、多选批量并发下载队列、磁链/BT云离线、STRM影视库302直连播放网关、Web访问密码保护及系统日志中心。【网页访问说明】除在飞牛桌面点击图标打开窗口外，亦可在浏览器直接访问 http://<NAS_IP>:8998（默认端口：8998）独立运行。"
arch="{arch_val}"
platform="{platform_val}"
maintainer="chaos"
maintainer_url="https://github.com/lawzhougc/guangyapan-fnos"
distributor="chaos"
distributor_url="https://github.com/lawzhougc/guangyapan-fnos"
display_name="光鸭网盘"
desktop_uidir="ui"
desktop_applaunchname="guangyapan.Application"
service_port="8998"
source="thirdparty"
reloadui="yes"
install_type="root"
checkport="false"
micro_app="true"
disable_authorization_path="true"
changelog="[{arch_tag.upper()} 架构] {changelog_text}"
"""
    _write_lf_text(os.path.join(pkg_root, "manifest"), manifest_content)

    # Copy config/* directly from repo config/
    repo_config_dir = os.path.join(BASE_DIR, "config")
    for cfg_name in os.listdir(repo_config_dir):
        src_cfg = os.path.join(repo_config_dir, cfg_name)
        if os.path.isfile(src_cfg):
            _copy_lf_text_file(src_cfg, os.path.join(pkg_root, "config", cfg_name))

    # Copy cmd/* directly from repo cmd/ (single source of truth, LF-normalized)
    repo_cmd_dir = os.path.join(BASE_DIR, "cmd")
    for cmd_name in os.listdir(repo_cmd_dir):
        src_cmd = os.path.join(repo_cmd_dir, cmd_name)
        if os.path.isfile(src_cmd):
            _copy_lf_text_file(src_cmd, os.path.join(pkg_root, "cmd", cmd_name))

    # Copy app.tgz into outer pkg_root
    shutil.copy2(app_tgz_path, os.path.join(pkg_root, "app.tgz"))

    with open(official_icon, "rb") as f:
        official_icon_bytes = f.read()

    # 3. Create the final .fpk archive using python tarfile
    print(f"Creating FPK package: {output_fpk} ...")
    with tarfile.open(output_fpk, "w:gz") as fpk:
        for root, dirs, files in os.walk(pkg_root):
            for dname in dirs:
                full_d = os.path.join(root, dname)
                rel_d = os.path.relpath(full_d, pkg_root).replace("\\", "/") + "/"
                ti = fpk.gettarinfo(full_d, arcname=rel_d)
                ti.uid = 0
                ti.gid = 0
                ti.uname = "root"
                ti.gname = "root"
                ti.mode = 0o755
                fpk.addfile(ti)
            for fname in files:
                full_path = os.path.join(root, fname)
                rel_path = os.path.relpath(full_path, pkg_root).replace("\\", "/")
                ti = fpk.gettarinfo(full_path, arcname=rel_path)
                ti.uid = 0
                ti.gid = 0
                ti.uname = "root"
                ti.gname = "root"
                ti.mode = 0o755 if rel_path.startswith("cmd/") else 0o644
                with open(full_path, "rb") as fp:
                    fpk.addfile(ti, fp)

        # Add ICON.PNG, ICON_256.PNG, and icon.png explicitly with exact case
        for icon_name in ["ICON.PNG", "ICON_256.PNG", "icon.png"]:
            ti = tarfile.TarInfo(name=icon_name)
            ti.size = len(official_icon_bytes)
            ti.mode = 0o644
            ti.uid = 0
            ti.gid = 0
            ti.uname = "root"
            ti.gname = "root"
            ti.type = tarfile.REGTYPE
            fpk.addfile(ti, io.BytesIO(official_icon_bytes))

    size_bytes = os.path.getsize(output_fpk)
    with open(output_fpk, "rb") as fp:
        md5_hash = hashlib.md5(fp.read()).hexdigest()
    print(f"[{arch_tag.upper()}] FPK built successfully! Size: {size_bytes} bytes, MD5: {md5_hash}")

    return output_fpk


def verify_frontend_javascript():
    """Extract embedded JavaScript from web_server.py and verify syntax to prevent UI freeze."""
    from guangyapan.web_server import HTML_PAGE

    scripts = re.findall(r"<script\b[^>]*>(.*?)</script>", HTML_PAGE, re.DOTALL)
    for i, s in enumerate(scripts):
        if not s.strip():
            continue
        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
                tf.write(s)
                tmp_name = tf.name
            res = subprocess.run(["node", "--check", tmp_name], capture_output=True, text=True)
            if res.returncode != 0:
                print(f"\n❌ FATAL: 前端 JavaScript 语法校验失败 (Script #{i}):")
                print(res.stderr)
                raise RuntimeError("前端 JavaScript 存在语法解析错误，打包/部署已中止以杜绝界面假死！")
        except FileNotFoundError:
            raise RuntimeError("❌ [安全门禁] 必须在系统中安装 Node.js 用于严格校验前端 JavaScript 语法，杜绝页面假死！")
        finally:
            if tmp_name and os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except Exception:
                    pass
    print("🛡️ [安全门禁] 前端 JavaScript 语法解析 100% 验证通过！")


if __name__ == "__main__":
    verify_frontend_javascript()
    parser = argparse.ArgumentParser(description="Guangyapan fnOS FPK Builder")
    parser.add_argument("--arch", choices=["x86_64", "arm", "all"], default="all", help="Target architecture (default: all)")
    args = parser.parse_args()

    if args.arch == "all":
        build_package("x86_64")
        build_package("arm")
    else:
        build_package(args.arch)
