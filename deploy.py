#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
版权所有：上海伯镭科技有限公司
@File    : deploy.py
@Time    :  2026/09/26
@Author  : Fox
@Version :  2.0-toolchain
@Desc    : Toolchain Platform 管理工具 - 一键部署脚本
            包含：环境检测、依赖安装、数据备份、服务部署、状态自检
            优化：已安装环境自动跳过，支持 --skip-system / --skip-deps 快速部署
"""

import os
import sys
import subprocess
import shutil
import re
import argparse
from datetime import datetime
from pathlib import Path

# ---------- 项目常量 ----------
BASE_DIR = Path(__file__).resolve().parent
BACKEND_DIR = BASE_DIR / "backend"
REQUIREMENTS_PATH = BACKEND_DIR / "requirements.txt"
DATA_BK_ROOT = BASE_DIR / "ck" / "data" / "bk"      # 数据备份根目录（与后端备份结构一致）

SERVICE_NAME = "tool_web"        # systemd 服务名
SYSLOG_ID = "tool-web"           # journal 日志标识
SERVICE_PORT = 3143              # Web 服务端口
APP_MODULE = "main:app"          # uvicorn 应用入口

PIP_MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"

DEPLOY_REPORT = {
    "environment": {},
    "python_deps": {
        "already_installed": [],
        "newly_installed": [],
        "failed": []
    },
    "backup": {"count": 0, "path": None},
    "steps": [],
    "status": "success"
}


def run_cmd(cmd, capture=True, sudo=False):
    if sudo and os.geteuid() != 0:
        cmd = ["sudo"] + cmd
    try:
        if capture:
            result = subprocess.run(cmd, capture_output=True, text=True)
            return result.returncode, result.stdout.strip(), result.stderr.strip()
        else:
            subprocess.run(cmd)
            return 0, "", ""
    except Exception as e:
        return -1, "", str(e)


def get_current_user():
    """获取实际执行用户名（适配所有服务器环境，无需修改脚本）

    获取优先级：
      1. SUDO_USER   —— sudo 执行时记录的真实调用用户
      2. LOGNAME / USER / USERNAME —— 各发行版通用的环境变量
      3. getpass.getuser() —— 兜底方案
    不使用 os.getlogin()，因其依赖控制终端，在 systemd / cron / ssh 无 tty
    环境下会抛 OSError。
    """
    user = os.environ.get("SUDO_USER", "").strip()
    if user:
        return user
    for var in ("LOGNAME", "USER", "USERNAME"):
        user = os.environ.get(var, "").strip()
        if user and user != "root":
            return user
    try:
        import getpass
        user = getpass.getuser()
        if user and user != "root":
            return user
    except Exception:
        pass
    return "root"


def ensure_root(args):
    """确保以 root 权限运行；非 root 时提示使用 sudo 执行（会提示输入当前用户密码）

    --only-deps 模式仅安装 Python 依赖（pip --user），无需 root。
    """
    if os.geteuid() == 0:
        return
    if args.only_deps:
        print_warning("当前以普通用户运行，仅安装依赖模式（--only-deps）无需 root")
        return

    user = get_current_user()
    script = os.path.abspath(__file__)
    print_error("部署需要 root 权限（安装系统软件 / 写入 systemd 服务）")
    print_info(f"请使用以下命令重新执行（sudo 将提示输入用户 {user} 的密码）：")
    print_info(f"    sudo python3 {script}")
    try:
        answer = input("\n是否现在自动以 sudo 重新执行？[y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = "n"
    if answer in ("y", "yes"):
        cmd = ["sudo", sys.executable, script] + sys.argv[1:]
        sys.exit(subprocess.run(cmd).returncode)
    print_warning(f"已取消，请手动执行：sudo python3 {script}")
    sys.exit(1)


def print_info(msg):
    print(f"\033[94m[INFO] {msg}\033[0m")


def print_success(msg):
    print(f"\033[92m[SUCCESS] {msg}\033[0m")


def print_error(msg):
    print(f"\033[91m[ERROR] {msg}\033[0m")


def print_warning(msg):
    print(f"\033[93m[WARNING] {msg}\033[0m")


def check_python():
    print_info("检查 Python 环境...")
    rc, out, err = run_cmd(["python3", "--version"])
    if rc == 0:
        DEPLOY_REPORT["environment"]["python"] = out
        print_success(f"Python 版本: {out}")
        return True
    print_error("Python 3 未安装")
    return False


def check_pip():
    print_info("检查 pip 环境...")
    rc, out, err = run_cmd(["pip3", "--version"])
    if rc == 0:
        DEPLOY_REPORT["environment"]["pip"] = out
        print_success(f"pip 版本: {out}")
        return True
    print_error("pip3 未安装")
    return False


def install_python():
    print_info("安装 Python 和 pip...")
    rc, out, err = run_cmd(["apt", "update"], sudo=True)
    if rc != 0:
        print_error(f"更新包列表失败: {err}")
        return False
    rc, out, err = run_cmd(["apt", "install", "-y", "python3", "python3-pip"], sudo=True)
    if rc == 0:
        print_success("Python 和 pip 安装成功")
        return True
    print_error(f"安装失败: {err}")
    return False


def parse_requirements(req_path):
    packages = []
    with open(req_path, 'r') as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#'):
                clean_line = re.sub(r'\[.*?\]', '', line)
                match = re.match(r'^([a-zA-Z0-9_-]+)(?:(==|>=|<=|~=|>|<)(.+))?$', clean_line)
                if match:
                    name = match.group(1)
                    op = match.group(2)
                    version = match.group(3)
                    if op and version:
                        packages.append({"name": name, "spec": f"{op}{version}", "version": version})
                    else:
                        packages.append({"name": name, "spec": None, "version": None})
    return packages


def check_package_installed(name, version=None):
    rc, out, err = run_cmd(["pip3", "show", name])
    if rc != 0:
        return False, None
    installed_version = None
    for line in out.split('\n'):
        if line.startswith('Version:'):
            installed_version = line.split(':')[1].strip()
            break
    if installed_version:
        if version:
            if installed_version == version:
                return True, installed_version
            return False, installed_version
        return True, installed_version
    return False, None


def install_python_dependencies():
    """优化版 Python 依赖安装：批量检查，一次性安装缺失包（清华镜像）"""
    print_info("检查并安装 Python 依赖...")
    if not os.path.exists(REQUIREMENTS_PATH):
        print_error(f"依赖文件不存在: {REQUIREMENTS_PATH}")
        return False

    packages = parse_requirements(REQUIREMENTS_PATH)
    print_info(f"检测到 {len(packages)} 个依赖包")

    to_install = []
    for pkg in packages:
        installed, ver = check_package_installed(pkg["name"], pkg["version"])
        if installed:
            DEPLOY_REPORT["python_deps"]["already_installed"].append(f"{pkg['name']}=={ver}")
            print_info(f"  ✓ {pkg['name']}=={ver} 已安装，跳过")
        else:
            pkg_str = f"{pkg['name']}{pkg['spec'] if pkg['spec'] else ''}"
            to_install.append(pkg_str)
            if ver:
                print_info(f"  ↻ {pkg['name']} 当前版本 {ver}，将更新至要求版本 {pkg['spec']}")
            else:
                print_info(f"  ✗ {pkg['name']} 未安装，待安装")

    if not to_install:
        print_success("所有 Python 依赖均已安装，无需操作")
        return True

    # 批量安装缺失包（一次性命令，速度更快）
    print_info(f"批量安装 {len(to_install)} 个缺失包...")
    rc, out, err = run_cmd(
        ["pip3", "install", "--no-input", "-i", PIP_MIRROR] + to_install
    )
    if rc != 0:
        # 新版 Debian/Ubuntu 启用 PEP 668（externally-managed-environment）时回退重试
        print_warning("批量安装失败，尝试加 --break-system-packages 重试...")
        rc, out, err = run_cmd(
            ["pip3", "install", "--no-input", "--break-system-packages", "-i", PIP_MIRROR] + to_install
        )
    if rc != 0:
        print_warning(f"批量安装输出: {err or out}")

    # 再次验证
    failed = []
    for pkg_str in to_install:
        pkg_name = re.match(r'^([a-zA-Z0-9_-]+)', pkg_str).group(1)
        installed, ver = check_package_installed(pkg_name)
        if installed:
            DEPLOY_REPORT["python_deps"]["newly_installed"].append(f"{pkg_name}=={ver}")
            print_success(f"    ✓ {pkg_name}=={ver} 安装成功")
        else:
            failed.append(pkg_str)
            DEPLOY_REPORT["python_deps"]["failed"].append(pkg_str)
            print_error(f"    ✗ {pkg_str} 安装失败")

    if failed:
        print_warning(f"部分依赖安装失败，共 {len(failed)} 个")
        return True  # 非致命错误，继续部署

    print_success("所有缺失依赖安装成功")
    return True


def backup_data_files():
    """部署前备份 backend 下的数据文件（*.json）

    备份位置：ck/data/bk/<年>/<月>/<日>/deploy_<时分秒>/，与后端自动备份的
    目录结构保持一致；同一天多次部署互不覆盖。
    """
    print_info("备份数据文件...")
    if not BACKEND_DIR.exists():
        print_warning(f"后端目录不存在: {BACKEND_DIR}，跳过备份")
        return False

    json_files = sorted(BACKEND_DIR.glob("*.json"))
    if not json_files:
        print_warning("未发现数据文件（backend/*.json），跳过备份")
        return True

    now = datetime.now()
    backup_dir = DATA_BK_ROOT / now.strftime("%Y/%m/%d") / f"deploy_{now.strftime('%H%M%S')}"
    backup_dir.mkdir(parents=True, exist_ok=True)

    count = 0
    for src in json_files:
        try:
            shutil.copy2(src, backup_dir / src.name)
            count += 1
        except Exception as e:
            print_warning(f"备份 {src.name} 失败: {e}")

    if count:
        DEPLOY_REPORT["backup"]["count"] = count
        DEPLOY_REPORT["backup"]["path"] = str(backup_dir)
        print_success(f"已备份 {count} 个数据文件到 {backup_dir}")
        return True
    print_warning("数据文件备份失败")
    return False


def build_service_content():
    """根据实际执行用户 / 项目路径 / 端口动态生成 systemd 服务配置"""
    current_user = get_current_user()
    python3_path = shutil.which("python3") or "/usr/bin/python3"
    return f"""[Unit]
Description=Toolchain Platform Web Service
After=network.target network-online.target
Wants=network-online.target

[Service]
Type=simple
User={current_user}
Group={current_user}
WorkingDirectory={BACKEND_DIR}
ExecStart={python3_path} -m uvicorn {APP_MODULE} --host 0.0.0.0 --port {SERVICE_PORT}
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal
SyslogIdentifier={SYSLOG_ID}

[Install]
WantedBy=multi-user.target
"""


def deploy_systemd_service():
    print_info("部署 systemd 服务...")
    target_path = f"/etc/systemd/system/{SERVICE_NAME}.service"
    service_content = build_service_content()

    # 检查现有服务是否相同，避免重复写入
    need_write = True
    if os.path.exists(target_path):
        with open(target_path, 'r') as f:
            existing = f.read()
        if existing.strip() == service_content.strip():
            need_write = False
            print_info("systemd 服务配置已是最新，跳过写入")

    if need_write:
        try:
            with open(target_path, 'w') as f:
                f.write(service_content)
        except Exception as e:
            print_error(f"写入服务文件失败: {e}")
            return False

    for cmd, desc in (
        (["systemctl", "daemon-reload"], "重载 systemd 失败"),
        (["systemctl", "enable", SERVICE_NAME], "启用开机自启失败"),
        (["systemctl", "restart", SERVICE_NAME], "启动/重启服务失败"),
    ):
        rc, out, err = run_cmd(cmd, sudo=True)
        if rc != 0:
            print_error(f"{desc}: {err or out}")
            return False

    print_success("systemd 服务部署成功")
    return True


def check_service_status():
    print_info("检查服务状态...")
    rc, out, err = run_cmd(["systemctl", "is-active", SERVICE_NAME], sudo=True)
    if rc == 0 and out == "active":
        DEPLOY_REPORT["environment"]["service_status"] = "running"
        print_success("服务运行正常")
    else:
        DEPLOY_REPORT["environment"]["service_status"] = "failed"
        print_warning(f"服务状态异常: {out or err}（可执行 journalctl -u {SERVICE_NAME} -n 50 查看日志）")


def check_port_status():
    print_info("检查端口状态...")
    rc, out, err = run_cmd(["ss", "-tlnp"])
    if f":{SERVICE_PORT} " in out or out.endswith(f":{SERVICE_PORT}"):
        DEPLOY_REPORT["environment"]["port_status"] = "open"
        print_success(f"端口 {SERVICE_PORT} 已监听")
    else:
        DEPLOY_REPORT["environment"]["port_status"] = "closed"
        print_warning(f"端口 {SERVICE_PORT} 未监听")


def print_deploy_report():
    print("\n" + "=" * 60)
    print("  部署报告")
    print("=" * 60)

    print("\n【环境检测结果】")
    for key, value in DEPLOY_REPORT["environment"].items():
        key_cn = {
            "python": "Python",
            "pip": "pip",
            "service_status": "服务状态",
            "port_status": "端口状态"
        }.get(key, key)
        status_icon = "✓" if value else "✗"
        print(f"  {status_icon} {key_cn}: {value}")

    print("\n【Python 依赖安装报告】")
    print(f"  已安装: {len(DEPLOY_REPORT['python_deps']['already_installed'])} 个")
    print(f"  新安装: {len(DEPLOY_REPORT['python_deps']['newly_installed'])} 个")
    print(f"  安装失败: {len(DEPLOY_REPORT['python_deps']['failed'])} 个")

    if DEPLOY_REPORT["python_deps"]["already_installed"]:
        print("\n  已安装列表:")
        for pkg in DEPLOY_REPORT["python_deps"]["already_installed"]:
            print(f"    ✓ {pkg}")

    if DEPLOY_REPORT["python_deps"]["newly_installed"]:
        print("\n  新安装列表:")
        for pkg in DEPLOY_REPORT["python_deps"]["newly_installed"]:
            print(f"    ✓ {pkg}")

    if DEPLOY_REPORT["python_deps"]["failed"]:
        print("\n  安装失败列表:")
        for pkg in DEPLOY_REPORT["python_deps"]["failed"]:
            print(f"    ✗ {pkg}")

    print("\n【数据备份】")
    backup = DEPLOY_REPORT["backup"]
    if backup["count"]:
        print(f"  ✓ 已备份 {backup['count']} 个数据文件")
        print(f"    备份位置: {backup['path']}")
    else:
        print("  - 本次未产生备份")

    print("\n【部署步骤状态】")
    for step in DEPLOY_REPORT["steps"]:
        status = "✓" if step["status"] else "✗"
        print(f"  {status} {step['name']}")

    print("\n" + "=" * 60)
    if DEPLOY_REPORT["status"] == "success":
        print_success("  部署完成！")
    else:
        print_warning("  部署部分完成，请检查上述失败项")
    print("=" * 60)
    print(f"\n访问地址: http://<服务器IP>:{SERVICE_PORT}")
    print(f"日志查看: journalctl -u {SERVICE_NAME} -f")


def main():
    parser = argparse.ArgumentParser(description="Toolchain Platform 管理工具 - 一键部署脚本")
    parser.add_argument("--skip-system", action="store_true",
                        help="跳过系统环境检查与安装（Python/pip），仅部署应用")
    parser.add_argument("--skip-deps", action="store_true",
                        help="跳过 Python 依赖安装")
    parser.add_argument("--only-deps", action="store_true",
                        help="仅安装 Python 依赖，跳过数据备份与服务部署")
    args = parser.parse_args()

    print("=" * 60)
    print("  Toolchain Platform 管理工具 - 一键部署脚本 v2.0")
    print("=" * 60)

    # 非 root 运行时提示 sudo 执行（--only-deps 免 sudo），可选择自动拉起
    ensure_root(args)

    # ---------- 第一步：环境检测（Python / pip） ----------
    if not args.skip_system:
        print("\n" + "=" * 60)
        print("  第一步：环境检测")
        print("=" * 60)

        checks = [
            ("Python", check_python, install_python),
            ("pip", check_pip, install_python),
        ]

        for name, check_func, install_func in checks:
            if not check_func():
                print_info(f"正在安装 {name}...")
                if not install_func():
                    print_error(f"{name} 安装失败，退出部署")
                    DEPLOY_REPORT["status"] = "failed"
                    DEPLOY_REPORT["steps"].append({"name": f"安装 {name}", "status": False})
                    print_deploy_report()
                    sys.exit(1)
                DEPLOY_REPORT["steps"].append({"name": f"安装 {name}", "status": True})
            else:
                DEPLOY_REPORT["steps"].append({"name": f"检测 {name}", "status": True})
    else:
        print_info("--skip-system 已指定，跳过系统环境检测")
        DEPLOY_REPORT["steps"].append({"name": "跳过系统环境检测", "status": True})

    # ---------- 第二步：Python 依赖安装 ----------
    if not args.skip_deps:
        print("\n" + "=" * 60)
        print("  第二步：安装 Python 依赖")
        print("=" * 60)

        if not install_python_dependencies():
            print_error("Python 依赖安装失败")
            DEPLOY_REPORT["status"] = "failed"
            DEPLOY_REPORT["steps"].append({"name": "安装 Python 依赖", "status": False})
            print_deploy_report()
            sys.exit(1)
        DEPLOY_REPORT["steps"].append({"name": "安装 Python 依赖", "status": True})
    else:
        print_info("--skip-deps 已指定，跳过 Python 依赖安装")
        DEPLOY_REPORT["steps"].append({"name": "跳过 Python 依赖安装", "status": True})

    if args.only_deps:
        print_success("仅安装依赖模式完成")
        print_deploy_report()
        return

    # ---------- 第三步：数据备份 ----------
    print("\n" + "=" * 60)
    print("  第三步：数据备份")
    print("=" * 60)

    if backup_data_files():
        DEPLOY_REPORT["steps"].append({"name": "数据备份", "status": True})
    else:
        # 备份失败不阻断部署：服务部署/重启不会修改数据文件
        print_warning("数据备份未完成，继续部署（服务重启不会修改数据文件）")
        DEPLOY_REPORT["steps"].append({"name": "数据备份", "status": False})

    # ---------- 第四步：服务部署 ----------
    print("\n" + "=" * 60)
    print("  第四步：部署 systemd 服务")
    print("=" * 60)

    if deploy_systemd_service():
        DEPLOY_REPORT["steps"].append({"name": "部署 systemd 服务", "status": True})
    else:
        DEPLOY_REPORT["status"] = "failed"
        DEPLOY_REPORT["steps"].append({"name": "部署 systemd 服务", "status": False})

    # ---------- 第五步：状态自检 ----------
    print("\n" + "=" * 60)
    print("  第五步：状态自检")
    print("=" * 60)

    check_service_status()
    check_port_status()

    print_deploy_report()


if __name__ == "__main__":
    main()
