#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# ========== 调试与性能配置 ==========
import faulthandler
faulthandler.enable()  # 启用故障处理器，在发生段错误(SIGSEGV)时自动输出 Python 堆栈跟踪
import sys
sys.setrecursionlimit(1000000)  # 提高递归深度上限，防止深层 GUI 回调或递归操作触发 RecursionError


"""
ROS2 Docker 仿真车辆管理工具 - Ubuntu 版
======================================================

"""

# ========== 标准库导入 ==========
import os
import re
import json
import time
import shutil
import subprocess
import threading
import tempfile
import tkinter as tk
from tkinter import filedialog, messagebox, ttk, scrolledtext
from queue import Queue
from concurrent.futures import ThreadPoolExecutor, as_completed
import glob
import psutil
import socket   # 红绿灯模拟器所需

# ========== sudo 配置（换机器时通常只需改这里） ==========
# 权限约定：
#   1. docker 命令一律【不带 sudo】直接执行 —— 前提是当前用户已加入 docker 组：
#        sudo usermod -aG docker $USER   （执行后需注销重新登录生效）
#   2. 少数必须 root 权限的系统操作（apt 安装/卸载、dpkg 装 deb、更换 apt 源等）
#      统一走下方 run_sudo()，自动从 stdin 提供密码，无需人工在终端输入。
#
# ★ 换机器时：只需把 SUDO_PASSWORD 改成新机器当前用户的 sudo 密码；
#   若新机器用户同样在 docker 组，其余代码无需任何改动。
SUDO_PASSWORD = "boonray"

def run_sudo(cmd, **kwargs):
    """sudo 命令统一入口（自动带密码，避免终端交互式输密码）。

    用法与 subprocess.run 完全一致，唯一区别：
      - 当 cmd 为列表且以 "sudo" 开头时，自动改为 sudo -S 并通过 stdin
        传入 SUDO_PASSWORD（-S 表示从标准输入读密码，-p "" 屏蔽提示符）；
      - 其余命令原样执行，等价于直接调用 subprocess.run。

    示例：
        run_sudo(["sudo", "apt", "install", "-y", "tmux"], capture_output=True, text=True)
        run_sudo(["sudo", "cp", src, dst])

    注意：
      - 仅支持列表形式 cmd，不支持 shell=True 的字符串命令；
      - docker 命令已免 sudo（用户在 docker 组），不要再传 sudo 前缀。
    """
    if cmd and isinstance(cmd, (list, tuple)) and cmd[0] == "sudo":
        cmd = ["sudo", "-S", "-p", ""] + list(cmd[1:])
        kwargs.setdefault("text", True)
        kwargs["input"] = SUDO_PASSWORD + "\n"
    return subprocess.run(cmd, **kwargs)

# ========== 常量配置 ==========
# ROS2 默认路径和镜像配置字典
ROS2_DEFAULT = {
    "launch_dir": os.path.expanduser("~/robotruck_ros2/install/simulation_launches/share/simulation_launches/launch"),
    "scripts_dir": os.path.expanduser("~/robotruck_ros2/Docker/scripts"),
    "logs_dir": os.path.expanduser("~/robotruck_ros2/Docker/logs"),
    "host_install": os.path.expanduser("~/robotruck_ros2/install"),
    "container_install": "/home/boonray/install",
    "docker_image": "ros2_humble_image:v1",
    "bag_storage": os.path.expanduser("~/robotruck_ros2/Docker/bags"),
    "container_bag_path": "/home/boonray/.boonray/bagfiles",
    "config_dir": os.path.expanduser("~/robotruck_ros2/install/simulation_launches/share/simulation_launches/config")
}
# 模拟反馈选项配置：定义可通过话题发布的车辆状态参数
# 每个选项包含：key(参数键)、aliases(别名列表)、values(可选值)、map(值到数字的映射)、range(有效范围)
SIM_FEEDBACK_OPTS = {
    "驾驶模式": {"key": "drive", "aliases": ["d", "drive_status", "ds", "drive"], "values": ["人工模式","遥控模式","自动模式","手动模式"], "map": {v:str(i) for i,v in enumerate(["人工模式","遥控模式","自动模式","手动模式"])}, "range": (0,3)},
    "剩余油量": {"key": "fuel", "aliases": ["f", "fuel_level", "fl", "fuel"], "value_type": "float", "range": (0.0, 100.0)},
    "举升系统故障": {"key": "lift", "aliases": ["l", "lift_fault", "lf", "lift"], "values": ["正常","异常"], "map": {"正常":"0","异常":"1"}, "range": (0,1)},
    "刹车系统故障": {"key": "brake", "aliases": ["b", "brake_fault", "bf", "brake"], "values": ["正常","异常"], "map": {"正常":"0","异常":"1"}, "range": (0,1)},
    "转向系统故障": {"key": "steering", "aliases": ["s", "steering_fault", "sf", "steering"], "values": ["正常","异常"], "map": {"正常":"0","异常":"1"}, "range": (0,1)},
    "手刹系统故障": {"key": "epb", "aliases": ["e", "epb_fault", "ef", "epb"], "values": ["正常","异常"], "map": {"正常":"0","异常":"1"}, "range": (0,1)},
    "变速箱故障": {"key": "transmission", "aliases": ["t", "transmission_fault", "tf", "transmission"], "values": ["正常","异常"], "map": {"正常":"0","异常":"1"}, "range": (0,1)},
    "发动机故障": {"key": "engine", "aliases": ["en", "engine_fault"], "values": ["正常","异常"], "map": {"正常":"0","异常":"1"}, "range": (0,1)},
    "雨棚展开状态": {"key": "unfold", "aliases": ["cu", "canopy_unfold_state"], "values": ["停止","展开"], "map": {"停止":"0","展开":"1"}, "range": (0,1)},
    "雨棚折叠状态": {"key": "fold", "aliases": ["cf", "canopy_fold_state"], "values": ["停止","折叠"], "map": {"停止":"0","折叠":"1"}, "range": (0,1)},
    "举升角度": {"key": "angle", "values": ["0°","10°","20°","30°","40°","50°"], "map": {f"{v}°":str(int(v)) for v in range(0,51,10)}, "range": (0,50)},
    "俯仰角 pitch": {"key": "pitch", "values": ["0°","5°","10°","15°","20°"], "map": {f"{v}°":str(v) for v in range(0,21,5)}, "range": (0,20)},
    "手刹状态(epb_test)": {"key": "epb_test", "values": ["松开","拉起"], "map": {"松开":"0","拉起":"1"}, "range": (0,1)},
}
# ROS2 参数设置选项：定义可通过 ros2 param set 修改的车辆参数
PARAM_SETTINGS = {
    "轮胎温度 (tt)": {"param": "tt", "values": ["50","100","150","200"], "desc": "轮胎温度(℃)"},
    "胎压 (tp)": {"param": "tp", "values": ["1200","2000","3000","4000"], "desc": "胎压(kPa)"},
    "前桥气压 (fa)": {"param": "fa", "values": ["800","835","850","900"], "desc": "前桥气压(kPa)"},
    "后桥气压 (ra)": {"param": "ra", "values": ["800","835","850","900"], "desc": "后桥气压(kPa)"},
    "主正继电器1温度 (mpr1)": {"param": "mpr1", "values": ["40","60","80","100"], "desc": "温度(℃)"},
    "主正继电器2温度 (mpr2)": {"param": "mpr2", "values": ["40","60","80","100"], "desc": "温度(℃)"},
    "主负继电器温度 (mnr1)": {"param": "mnr1", "values": ["40","60","80","100"], "desc": "温度(℃)"},
    "手刹压力 (epb_pressure)": {"param": "epb_pressure", "values": ["0","780","105"], "desc": "压力值(仅ROS2 W版)"},
}

# ========== 主题管理系统 ==========
class ThemeManager:
    """主题管理器：提供浅色(LIGHT)和深色(DARK)两套配色方案，通过类方法 get() 按名称获取主题字典"""
    # 浅色主题配色方案
    LIGHT = {
        "name": "浅色",
        "bg": "#F5F6FA",
        "fg": "#2C3E50",
        "frame_bg": "#FFFFFF",
        "frame_fg": "#2C3E50",
        "labelframe_bg": "#FFFFFF",
        "labelframe_fg": "#34495E",
        "button_bg": "#3498DB",
        "button_fg": "#FFFFFF",
        "button_active_bg": "#2980B9",
        "entry_bg": "#FFFFFF",
        "entry_fg": "#2C3E50",
        "text_bg": "#FFFFFF",
        "text_fg": "#2C3E50",
        "tree_bg": "#FFFFFF",
        "tree_fg": "#2C3E50",
        "tree_heading_bg": "#ECF0F1",
        "tree_heading_fg": "#2C3E50",
        "tree_selected_bg": "#3498DB",
        "tree_selected_fg": "#FFFFFF",
        "accent": "#3498DB",
        "accent_light": "#EBF5FB",
        "success": "#27AE60",
        "warning": "#F39C12",
        "error": "#E74C3C",
        "info": "#2980B9",
        "border": "#D5D8DC",
        "toolbar_bg": "#2C3E50",
        "toolbar_fg": "#FFFFFF",
        "notebook_bg": "#F5F6FA",
        "notebook_fg": "#2C3E50",
        "notebook_tab_bg": "#FFFFFF",
        "notebook_tab_fg": "#2C3E50",
        "notebook_active_bg": "#3498DB",
        "notebook_active_fg": "#FFFFFF",
        "scrollbar_bg": "#BDC3C7",
        "status_bg": "#ECF0F1",
        "status_fg": "#7F8C8D",
        "title_fg": "#1A5276",
        "subtitle_fg": "#7F8C8D",
        "code_bg": "#F0F8FF",
        "code_fg": "#27AE60",
        "hint_fg": "#95A5A6",
        "separator": "#BDC3C7",
    }
    # 深色主题配色方案
    DARK = {
        "name": "深色",
        "bg": "#1A1A2E",
        "fg": "#E0E0E0",
        "frame_bg": "#16213E",
        "frame_fg": "#E0E0E0",
        "labelframe_bg": "#16213E",
        "labelframe_fg": "#82AAFF",
        "button_bg": "#0F3460",
        "button_fg": "#E0E0E0",
        "button_active_bg": "#1A5276",
        "entry_bg": "#0F3460",
        "entry_fg": "#E0E0E0",
        "text_bg": "#0F3460",
        "text_fg": "#E0E0E0",
        "tree_bg": "#16213E",
        "tree_fg": "#E0E0E0",
        "tree_heading_bg": "#0F3460",
        "tree_heading_fg": "#82AAFF",
        "tree_selected_bg": "#533483",
        "tree_selected_fg": "#FFFFFF",
        "accent": "#82AAFF",
        "accent_light": "#1A1A3E",
        "success": "#4CAF50",
        "warning": "#FFB74D",
        "error": "#EF5350",
        "info": "#64B5F6",
        "border": "#2A2A4A",
        "toolbar_bg": "#0F3460",
        "toolbar_fg": "#E0E0E0",
        "notebook_bg": "#1A1A2E",
        "notebook_fg": "#E0E0E0",
        "notebook_tab_bg": "#16213E",
        "notebook_tab_fg": "#B0B0B0",
        "notebook_active_bg": "#533483",
        "notebook_active_fg": "#FFFFFF",
        "scrollbar_bg": "#2A2A4A",
        "status_bg": "#0F3460",
        "status_fg": "#B0B0B0",
        "title_fg": "#82AAFF",
        "subtitle_fg": "#B0B0B0",
        "code_bg": "#0F3460",
        "code_fg": "#4CAF50",
        "hint_fg": "#6A6A8A",
        "separator": "#2A2A4A",
    }

    @classmethod
    def get(cls, theme_name):
        """根据主题名称返回对应的配色字典"""
        return cls.DARK if theme_name == "dark" else cls.LIGHT

# ========== ROS2 脚本生成器 ==========
class ROS2ScriptGenerator:
    """ROS2 Docker 启动脚本生成器：扫描 launch 目录，为每个 .py 文件生成对应的启动/停止脚本"""
    def __init__(self, cfg):
        self.cfg = cfg  # 存储配置参数

    def get_launch_files(self):
        """获取 launch 目录下所有 .py 文件，返回 (base_name, py_file, safe_base_name) 元组列表"""
        launch_dir = self.cfg["launch_dir"]
        if not os.path.isdir(launch_dir):
            raise RuntimeError(f"ROS2 launch 目录不存在: {launch_dir}")
        files = []
        for f in os.listdir(launch_dir):
            if not f.endswith('.py'):
                continue
            base = f[:-3]  # 去掉 .py 后缀
            safe_base = re.sub(r'[^a-zA-Z0-9_]', '_', base)  # 生成安全的容器名
            files.append((base, f, safe_base))
        if not files:
            raise RuntimeError(f"未在 {launch_dir} 中找到任何 .py launch 文件")
        return files

    def generate(self):
        """生成所有 launch 文件的启动/停止脚本"""
        launch_files = self.get_launch_files()
        os.makedirs(self.cfg["scripts_dir"], exist_ok=True)
        os.makedirs(self.cfg["logs_dir"], exist_ok=True)
        identifiers = []
        for base, py_file, safe_base in launch_files:
            self._write_start_script(base, py_file, safe_base)
            identifiers.append(base)
        self._write_batch_start(identifiers)
        self._write_batch_stop()
        self._write_stop_rviz()
        return identifiers

    def _write_start_script(self, base, py_file, safe_base):
        """为每个 launch 文件生成启动脚本"""
        script_path = os.path.join(self.cfg["scripts_dir"], f"start_docker_ros2_{safe_base}.sh")
        container_name = f"ros2_{safe_base}"
        self._write_auto_script(script_path, container_name, py_file)

    def _write_auto_script(self, script_path, container_name, py_file):
        """生成完整的 Docker 启动脚本内容，包含 ROS_DOMAIN_ID 自动检测、节点就绪等待（无 GPU 和资源限制）"""
        log_prefix = f"{container_name}_$(date +%Y%m%d_%H%M%S).log"
        # 从文件名中提取数字作为 ROS_DOMAIN_ID
        numbers = re.findall(r'\d+', py_file)
        domain_id = numbers[0] if numbers else "0"
        try:
            domain_id = str(int(domain_id) % 232)
        except:
            domain_id = "0"

        content = f'''#!/bin/bash
SCRIPT_DIR="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
cd "$SCRIPT_DIR"
[ -d "{self.cfg['host_install']}" ] || {{ echo "❌ 缺少挂载目录"; exit 1; }}
mkdir -p "{self.cfg['logs_dir']}"
docker ps -a --format '{{{{.Names}}}}' | grep -q "^{container_name}$" && docker stop {container_name} &>/dev/null && docker rm {container_name} &>/dev/null
echo "▶ 启动 ROS2 仿真车辆 {container_name} (py 文件: {py_file})"
# 启动 Docker 容器（特权模式，自动删除）
CONTAINER_ID=$(docker run -d --privileged=true --rm \\
    --env=DISPLAY --env=QT_X11_NO_MITSHM=1 \\
    --env=ROS_DOMAIN_ID={domain_id} \\
    --env=RMW_IMPLEMENTATION=rmw_fastrtps_cpp \\
    -v /tmp/.X11-unix:/tmp/.X11-unix:rw \\
    -v "{self.cfg['host_install']}":"{self.cfg['container_install']}" \\
    -v /dev/input/js0:/dev/input/js0 \\
    -v /etc/localtime:/etc/localtime:ro \\
    -v /etc/timezone:/etc/timezone:ro \\
    -v "{self.cfg['logs_dir']}":/log \\
    --name {container_name} {self.cfg['docker_image']} \\
    bash -c "source {self.cfg['container_install']}/setup.bash && export ROS_DOMAIN_ID={domain_id} && export RMW_IMPLEMENTATION=rmw_fastrtps_cpp && ros2 launch simulation_launches {py_file} > /log/{log_prefix} 2>&1")
if [ $? -ne 0 ]; then
    echo "❌ Docker 容器创建失败"
    exit 1
fi
echo "$CONTAINER_ID"
for i in $(seq 1 15); do
    sleep 1
    if ! docker ps --format '{{{{.Names}}}}' | grep -q "^{container_name}$"; then
        echo "❌ 容器启动后立即退出，启动失败"
        LOG_FILE=$(ls -t "{self.cfg['logs_dir']}"/{container_name}_*.log 2>/dev/null | head -1)
        if [ -n "$LOG_FILE" ]; then
            echo "☰ 错误日志 ($LOG_FILE):"
            cat "$LOG_FILE"
        fi
        exit 1
    fi
done

# 等待 ROS 2 节点真正加入 DDS 网络（最长 120 秒）
echo "⏳ 等待 ROS 2 节点就绪..."
WAIT_NODE=120
for i in $(seq 1 $WAIT_NODE); do
    sleep 1
    NODES=$(docker exec "$CONTAINER_ID" bash -c "source {self.cfg['container_install']}/setup.bash && ros2 node list 2>/dev/null" | grep -v "/rosout" | grep -v "/parameter_events" || true)
    if [ -n "$NODES" ]; then
        echo "✅ 检测到 ROS 2 节点: $NODES"
        break
    fi
    if [ $i -eq $WAIT_NODE ]; then
        echo "❌ 超时：未检测到 ROS 2 节点（可能资源下载失败或节点初始化卡死）"
        LOG_FILE=$(ls -t "{self.cfg['logs_dir']}"/{container_name}_*.log 2>/dev/null | head -1)
        if [ -n "$LOG_FILE" ]; then
            echo "☰ 最后 50 行日志:"
            tail -50 "$LOG_FILE"
        fi
        exit 1
    fi
done

echo "✅ {container_name} 启动成功"
echo "☰ 日志文件: {self.cfg['logs_dir']}/{log_prefix}"
'''
        with open(script_path, 'w', encoding='utf-8') as f:
            f.write(content)
        os.chmod(script_path, os.stat(script_path).st_mode | 0o111)

    def _write_batch_start(self, identifiers):
        path = os.path.join(self.cfg["scripts_dir"], "batch_start_ros2.sh")
        content = f'''#!/bin/bash
    SCRIPT_DIR="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"; cd "$SCRIPT_DIR"
    scripts=($(ls start_docker_ros2_*.sh 2>/dev/null | sed 's/start_docker_ros2_\\(.*\\)\\.sh/\\1/'))
    [ $# -eq 0 ] && {{ echo "用法: $0 auto"; exit 1; }}
    if [ ! -d "{self.cfg['host_install']}" ]; then echo "❌ 挂载目录缺失"; exit 1; fi
    echo "将启动 ${{#scripts[@]}} 辆ROS2车: ${{scripts[@]}}"
    read -p "继续? (y/N) " c; [[ ! "$c" =~ [Yy] ]] && exit 0
    s=0; f=0
    for id in ${{scripts[@]}}; do
        ./start_docker_ros2_$id.sh && ((s++)) || ((f++))
    done
    echo "✅成功:$s ❌失败:$f"
    '''
        with open(path, 'w') as f:
            f.write(content)
        os.chmod(path, os.stat(path).st_mode | 0o111)

    def _write_batch_stop(self):
        path = os.path.join(self.cfg["scripts_dir"], "batch_stop_ros2.sh")
        content = '''#!/bin/bash
    containers=$(docker ps -a --format "{{.Names}}" | grep -E '^ros2_' | sort -V)
    [ -z "$containers" ] && { echo "无ROS2容器"; exit 0; }
    echo "$containers" | while read name; do docker stop "$name" >/dev/null 2>&1 && echo "✅ $name" || echo "⚠️ $name"; done
    '''
        with open(path, 'w') as f:
            f.write(content)
        os.chmod(path, os.stat(path).st_mode | 0o111)

    def _write_stop_rviz(self):
        path = os.path.join(self.cfg["scripts_dir"], "stop_all_rviz_ros2.sh")
        with open(path, 'w') as f:
            f.write("#!/bin/bash\npkill -f rviz && echo '✅已关闭' || echo 'ℹ️无rviz进程'")
        os.chmod(path, os.stat(path).st_mode | 0o111)

# ========== Docker 管理器 ==========
class DockerManager:
    """Docker 操作封装：提供容器列表、启停、资源调整、镜像管理等静态方法"""

    @staticmethod
    def run_cmd(cmd, timeout=30):
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
        except subprocess.TimeoutExpired:
            return -1, "", "命令超时"
        except Exception as e:
            return -1, "", str(e)

    @classmethod
    def list_containers(cls, running_only=True, filter_name=None):
        fmt = "{{.Names}}\t{{.Status}}\t{{.Image}}\t{{.CreatedAt}}"
        cmd = ["docker", "ps"] + ([] if running_only else ["-a"]) + ["--format", fmt]
        rc, out, _ = cls.run_cmd(cmd)
        if rc != 0:
            return []
        containers = []
        for line in out.split('\n'):
            if not line.strip():
                continue
            parts = line.split('\t')
            if len(parts) >= 4:
                name, status, image, created = parts[0], parts[1], parts[2], parts[3]
                if filter_name and not name.startswith(filter_name):
                    continue
                containers.append({"name": name, "status": status, "image": image, "created": created})
        return containers

    @classmethod
    def stop_container(cls, name):
        return cls.run_cmd(["docker", "stop", name])

    @classmethod
    def stop_all_ros2_containers(cls):
        containers = cls.list_containers(running_only=True, filter_name="ros2_")
        results = []
        for c in containers:
            rc, _, err = cls.stop_container(c["name"])
            results.append((c["name"], rc == 0, err))
        return results

    @classmethod
    def get_container_info(cls, name, format_str):
        cmd = ["docker", "inspect", "--format", format_str, name]
        rc, out, _ = cls.run_cmd(cmd)
        return out if rc == 0 else None

    @classmethod
    def update_resources(cls, name, cpus=None, memory_gb=None):
        cmd = ["docker", "update"]
        if cpus is not None:
            cmd.extend(["--cpus", str(cpus)])
        if memory_gb is not None:
            cmd.extend(["--memory", f"{memory_gb}g"])
        cmd.append(name)
        return cls.run_cmd(cmd)

    @classmethod
    def exec_command(cls, name, command, detach=False):
        if detach:
            cmd = ["docker", "exec", "-d", name, "bash", "-c", command]
        else:
            cmd = ["docker", "exec", name, "bash", "-c", command]
        return cls.run_cmd(cmd, timeout=60)

    @classmethod
    def list_images(cls):
        rc, out, _ = cls.run_cmd(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"])
        if rc != 0:
            return []
        return sorted(set([img for img in out.split() if img and not img.startswith('<none>')]))

    @classmethod
    def load_image(cls, tar_path):
        return cls.run_cmd(["docker", "load", "-i", tar_path])

    @classmethod
    def remove_image(cls, image_name):
        return cls.run_cmd(["docker", "rmi", image_name])

# ========== 系统监控器 ==========
class SystemMonitor:
    """系统监控器：采集 CPU、内存、GPU 及进程信息"""
    @staticmethod
    def get_system_status():
        cpu_percent = psutil.cpu_percent(interval=0.3)
        per_cpu = psutil.cpu_percent(percpu=True, interval=0.3)
        load_avg = psutil.getloadavg()
        mem = psutil.virtual_memory()
        swap = psutil.swap_memory()

        lines = []
        lines.append(f"CPU 整体使用率: {cpu_percent}%")
        lines.append(f"平均负载: {load_avg[0]:.2f}, {load_avg[1]:.2f}, {load_avg[2]:.2f}")
        lines.append(f"内存: {mem.percent}% (已用 {mem.used//1024**2}MB / 总计 {mem.total//1024**2}MB)")
        lines.append(f"Swap: {swap.percent}% (已用 {swap.used//1024**2}MB / 总计 {swap.total//1024**2}MB)")
        lines.append("每核心使用率:")
        for i in range(0, len(per_cpu), 4):
            line = ""
            for j in range(4):
                if i + j < len(per_cpu):
                    line += f"Core {i+j:2d}: {per_cpu[i+j]:5.1f}%   "
            lines.append(line.rstrip())
        lines.append("")

        try:
            cmd = (
                "nvidia-smi --query-gpu=index,name,driver_version,utilization.gpu,"
                "memory.total,memory.used,memory.free,temperature.gpu,power.draw,power.limit "
                "--format=csv,noheader,nounits"
            )
            result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=2)
            if result.returncode == 0:
                for line in result.stdout.strip().split("\n"):
                    if not line.strip():
                        continue
                    parts = [x.strip() for x in line.split(", ")]
                    if len(parts) >= 10:
                        idx, name, driver, gpu_util, mem_total, mem_used, mem_free, temp, power_draw, power_limit = parts
                        lines.append(f"\nGPU {idx}: {name} (驱动 {driver})")
                        lines.append(f"  利用率: {gpu_util}%  |  显存: {mem_used}MiB / {mem_total}MiB ({int(mem_used)/int(mem_total)*100:.1f}%)")
                        lines.append(f"  温度: {temp}°C  |  功耗: {power_draw}W / {power_limit}W")
            else:
                lines.append("\n⚠️ 无法获取 GPU 信息（未安装 NVIDIA 驱动或 nvidia-smi）")
        except Exception:
            lines.append("\n❌ GPU 信息读取错误")

        sys_text = "\n".join(lines)

        processes = []
        for proc in psutil.process_iter(['pid', 'username', 'cpu_percent', 'memory_percent', 'name', 'cmdline']):
            try:
                processes.append(proc.info)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        processes.sort(key=lambda x: x.get('cpu_percent', 0.0), reverse=True)
        top_procs = processes[:20]

        proc_data = []
        for p in top_procs:
            pid = p.get('pid', '')
            user = p.get('username', '')[:10]
            cpu = f"{p.get('cpu_percent', 0.0):.1f}"
            mem = f"{p.get('memory_percent', 0.0):.1f}"
            cmd_str = p.get('name', '')
            if p.get('cmdline'):
                cmd_str = ' '.join(p.get('cmdline'))[:100]
            proc_data.append((pid, user, cpu, mem, cmd_str))
        return sys_text, proc_data

# ========== 系统工具集 ==========
class SystemUtils:
    """系统工具集：软件安装、换源、证书拷贝、文件夹同步等静态方法"""
    @staticmethod
    def run_apt_install(package):
        cmds = [["sudo", "apt", "update"], ["sudo", "apt", "install", "-y", package]]
        logs = []
        for cmd in cmds:
            proc = run_sudo(cmd, capture_output=True, text=True)
            logs.append(proc.stdout + proc.stderr)
            if proc.returncode != 0:
                return False, "\n".join(logs)
        return True, "\n".join(logs)

    @staticmethod
    def install_from_deb(url, package_name):
        download_dir = os.path.expanduser("~/下载")
        os.makedirs(download_dir, exist_ok=True)
        deb_path = os.path.join(download_dir, f"{package_name}.deb")
        ret = subprocess.run(["wget", "-O", deb_path, url], capture_output=True, text=True)
        if ret.returncode != 0:
            return False, ret.stderr
        ret = run_sudo(["sudo", "dpkg", "-i", deb_path], capture_output=True, text=True)
        if ret.returncode != 0:
            run_sudo(["sudo", "apt", "install", "-f"], capture_output=True)
        return True, "安装完成"

    @staticmethod
    def change_software_source(source_url):
        run_sudo(["sudo", "cp", "/etc/apt/sources.list", "/etc/apt/sources.list.bak"])
        result = subprocess.run(["lsb_release", "-cs"], capture_output=True, text=True)
        codename = result.stdout.strip()
        new_content = f"""deb http://{source_url}/ubuntu/ {codename} main restricted universe multiverse
deb http://{source_url}/ubuntu/ {codename}-updates main restricted universe multiverse
deb http://{source_url}/ubuntu/ {codename}-backports main restricted universe multiverse
deb http://{source_url}/ubuntu/ {codename}-security main restricted universe multiverse
"""
        with tempfile.NamedTemporaryFile('w', delete=False) as tmp:
            tmp.write(new_content)
            tmp_path = tmp.name
        run_sudo(["sudo", "cp", tmp_path, "/etc/apt/sources.list"])
        os.unlink(tmp_path)
        run_sudo(["sudo", "apt", "update"])
        return True, f"已切换至 {source_url} 源"

    @staticmethod
    def copy_certificates(src_dir, dst_dir):
        if not os.path.isdir(src_dir):
            return False, f"源目录不存在: {src_dir}"
        os.makedirs(dst_dir, exist_ok=True)
        for item in os.listdir(src_dir):
            src_item = os.path.join(src_dir, item)
            dst_item = os.path.join(dst_dir, item)
            if os.path.isdir(src_item):
                if os.path.exists(dst_item):
                    shutil.rmtree(dst_item)
                shutil.copytree(src_item, dst_item)
            else:
                shutil.copy2(src_item, dst_item)
        return True, f"已切换证书: {src_dir} -> {dst_dir}"

    @staticmethod
    def sync_folder(src, dst):
        if not os.path.exists(src):
            return False, f"源路径不存在: {src}"
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(dst):
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copytree(src, dst)
        return True, f"同步成功: {src} -> {dst}"

    @staticmethod
    def clean_directory(dir_path):
        if not os.path.isdir(dir_path):
            return False, f"目录不存在: {dir_path}"
        for item in os.listdir(dir_path):
            item_path = os.path.join(dir_path, item)
            if os.path.isfile(item_path) or os.path.islink(item_path):
                os.unlink(item_path)
            elif os.path.isdir(item_path):
                shutil.rmtree(item_path)
        return True, f"已清空: {dir_path}"

    @staticmethod
    def switch_cloud_config(config_dir, new_ip):
        yaml_files = glob.glob(os.path.join(config_dir, "*.yaml")) + glob.glob(os.path.join(config_dir, "*.yml"))
        modified = 0
        for yaml_path in yaml_files:
            with open(yaml_path, 'r', encoding='utf-8') as f:
                lines = f.readlines()
            new_lines = []
            in_guardian = False
            guardian_indent = None
            changed = False
            for line in lines:
                stripped = line.lstrip()
                if re.match(r'^guardian_cloud:\s*$', stripped):
                    in_guardian = True
                    guardian_indent = len(line) - len(stripped)
                    new_lines.append(line)
                    continue
                if in_guardian:
                    current_indent = len(line) - len(line.lstrip())
                    if stripped and current_indent <= guardian_indent:
                        in_guardian = False
                    else:
                        if 'udp_server_url:' in line:
                            new_line = re.sub(r'udp_server_url:\s*[\d\.]+', f'udp_server_url: {new_ip}', line)
                            if new_line != line:
                                changed = True
                            new_lines.append(new_line)
                            continue
                        if 'mqtt_url:' in line:
                            new_line = re.sub(r'mqtt_url:\s*[\d\.]+', f'mqtt_url: {new_ip}', line)
                            if new_line != line:
                                changed = True
                            new_lines.append(new_line)
                            continue
                        if 'server_url:' in line:
                            pattern = r"(server_url:\s*['\"])(https?://)[\d\.]+(:\d+/)?(['\"]?)"
                            replacement = rf"\g<1>https://{new_ip}:1443/\g<4>"
                            new_line = re.sub(pattern, replacement, line)
                            if new_line != line:
                                changed = True
                            new_lines.append(new_line)
                            continue
                new_lines.append(line)
            if changed:
                with open(yaml_path, 'w', encoding='utf-8') as f:
                    f.writelines(new_lines)
                modified += 1
        return modified > 0, f"修改了 {modified} 个配置文件"

# ========== 红绿灯模拟器 ==========
class TrafficLightSender:
    """红绿灯 UDP 数据发送线程"""
    def __init__(self, config, log_callback=None):
        self.config = config
        self._running = False
        self._thread = None
        self._log_callback = log_callback

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=1.0)

    def _log(self, msg):
        if self._log_callback:
            self._log_callback(msg)

    def _run(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        host = self.config.get('host', '139.196.75.44')
        port = self.config.get('port', 1234)
        red_dur = self.config.get('red_duration', 5)
        green_dur = self.config.get('green_duration', 35)
        yellow_dur = self.config.get('yellow_duration', 3)
        sn = self.config.get('sn', 'hd_light2')
        # 固定灯序：红 -> 绿 -> 黄
        phases = [
            {"state": 2, "duration": red_dur},   # RED
            {"state": 3, "duration": green_dur}, # GREEN
            {"state": 1, "duration": yellow_dur},# YELLOW
        ]
        self._log(f"◉ 红绿灯模拟器启动 -> {host}:{port}, SN={sn}")
        self._log(f"  红灯 {red_dur}s, 绿灯 {green_dur}s, 黄灯 {yellow_dur}s")
        cycle = 0
        while self._running:
            cycle += 1
            for phase in phases:
                state = phase["state"]
                duration = phase["duration"]
                for tick in range(duration, 0, -1):
                    if not self._running:
                        break
                    # 每秒发送 2 次，每次间隔 0.5 秒
                    for _ in range(2):
                        if not self._running:
                            break
                        payload = {
                            "cycle": cycle,
                            "count_light_state": state,
                            "remain_time": tick,
                            "duration": duration,
                            "timestamp": int(time.time()),
                            "sn": sn
                        }
                        data = json.dumps({"method": "rt_message", "params": payload}, ensure_ascii=False)
                        data = "1@" + data
                        try:
                            sock.sendto(data.encode('utf-8'), (host, port))
                            self._log(f"[{self._state_name(state)}] 周期={cycle} 剩余={tick}s 数据已发送")
                        except Exception as e:
                            self._log(f"❌ 发送失败: {e}")
                        time.sleep(0.5)
            if not self._running:
                break
        sock.close()
        self._log("■ 红绿灯模拟器已停止")

    @staticmethod
    def _state_name(state):
        return {0:"黄闪",1:"黄灯",2:"红灯",3:"绿灯",4:"绿闪",5:"黑灯"}.get(state, str(state))

class TrafficLightDialog(tk.Toplevel):
    """红绿灯配置与运行对话框"""
    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("红绿灯模拟器 - 配置与运行")
        self.geometry("700x600")
        self.sender = None
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_ui(self):
        t = self.parent._theme
        self.configure(bg=t["bg"])
        main_frame = ttk.Frame(self)
        main_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        # 模式选择
        mode_frame = ttk.LabelFrame(main_frame, text="模式选择")
        mode_frame.pack(fill=tk.X, pady=5)
        self.mode_var = tk.StringVar(value="timer")
        for text, val in [("计时红绿灯", "timer"), ("交通红绿灯", "traffic"), ("破碎站红绿灯", "crusher")]:
            ttk.Radiobutton(mode_frame, text=text, variable=self.mode_var, value=val,
                            command=self._on_mode_change).pack(side=tk.LEFT, padx=10)

        # UDP 参数
        net_frame = ttk.LabelFrame(main_frame, text="UDP 参数")
        net_frame.pack(fill=tk.X, pady=5)
        row1 = ttk.Frame(net_frame)
        row1.pack(fill=tk.X, padx=5, pady=2)
        ttk.Label(row1, text="目标IP:").pack(side=tk.LEFT)
        self.host_entry = ttk.Entry(row1, width=20)
        self.host_entry.insert(0, "139.196.75.44")
        self.host_entry.pack(side=tk.LEFT, padx=5)
        ttk.Label(row1, text="端口:").pack(side=tk.LEFT, padx=(10,0))
        self.port_entry = ttk.Entry(row1, width=8)
        self.port_entry.insert(0, "1234")
        self.port_entry.pack(side=tk.LEFT, padx=5)
        ttk.Label(row1, text="SN标识:").pack(side=tk.LEFT, padx=(10,0))
        self.sn_entry = ttk.Entry(row1, width=15)
        self.sn_entry.insert(0, "hd_light2")
        self.sn_entry.pack(side=tk.LEFT, padx=5)

        # 灯态持续时间
        time_frame = ttk.LabelFrame(main_frame, text="灯态持续时间(秒)")
        time_frame.pack(fill=tk.X, pady=5)
        row2 = ttk.Frame(time_frame)
        row2.pack(fill=tk.X, padx=5, pady=2)
        ttk.Label(row2, text="红灯:").pack(side=tk.LEFT)
        self.red_spin = ttk.Spinbox(row2, from_=1, to=120, width=6)
        self.red_spin.set(5)
        self.red_spin.pack(side=tk.LEFT, padx=5)
        ttk.Label(row2, text="绿灯:").pack(side=tk.LEFT, padx=(10,0))
        self.green_spin = ttk.Spinbox(row2, from_=1, to=300, width=6)
        self.green_spin.set(35)
        self.green_spin.pack(side=tk.LEFT, padx=5)
        ttk.Label(row2, text="黄灯:").pack(side=tk.LEFT, padx=(10,0))
        self.yellow_spin = ttk.Spinbox(row2, from_=1, to=20, width=6)
        self.yellow_spin.set(3)
        self.yellow_spin.pack(side=tk.LEFT, padx=5)

        # 操作按钮
        btn_frame = ttk.Frame(main_frame)
        btn_frame.pack(fill=tk.X, pady=10)
        self.start_btn = ttk.Button(btn_frame, text="启动红绿灯", command=self.start_sender)
        self.start_btn.pack(side=tk.LEFT, padx=5)
        self.stop_btn = ttk.Button(btn_frame, text="停止红绿灯", command=self.stop_sender, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="关闭", command=self.on_close).pack(side=tk.RIGHT, padx=5)

        # 实时日志
        log_frame = ttk.LabelFrame(main_frame, text="实时日志")
        log_frame.pack(fill=tk.BOTH, expand=True, pady=5)
        self.log_text = scrolledtext.ScrolledText(log_frame, height=12, wrap=tk.WORD,
                                                  bg=t["text_bg"], fg=t["text_fg"],
                                                  font=("Consolas", 9))
        self.log_text.pack(fill=tk.BOTH, expand=True)
        self._on_mode_change()

    def _on_mode_change(self):
        mode = self.mode_var.get()
        if mode == "timer":
            self.red_spin.set(5); self.green_spin.set(35); self.yellow_spin.set(3)
        elif mode == "traffic":
            self.red_spin.set(30); self.green_spin.set(30); self.yellow_spin.set(3)
        elif mode == "crusher":
            self.red_spin.set(10); self.green_spin.set(20); self.yellow_spin.set(5)

    def _log(self, msg):
        timestamp = time.strftime("%H:%M:%S")
        self.log_text.insert(tk.END, f"[{timestamp}] {msg}\n")
        self.log_text.see(tk.END)

    def start_sender(self):
        if self.sender and self.sender._running:
            self._log("⚠️ 红绿灯已在运行中")
            return
        config = {
            "host": self.host_entry.get().strip(),
            "port": int(self.port_entry.get()),
            "red_duration": int(self.red_spin.get()),
            "green_duration": int(self.green_spin.get()),
            "yellow_duration": int(self.yellow_spin.get()),
            "sn": self.sn_entry.get().strip(),
            "mode": self.mode_var.get(),
        }
        self.sender = TrafficLightSender(config, log_callback=self._log)
        self.sender.start()
        self.start_btn.config(state=tk.DISABLED)
        self.stop_btn.config(state=tk.NORMAL)
        self._log("✅ 已启动红绿灯模拟器")

    def stop_sender(self):
        if self.sender:
            self.sender.stop()
            self.sender = None
        self.start_btn.config(state=tk.NORMAL)
        self.stop_btn.config(state=tk.DISABLED)

    def on_close(self):
        self.stop_sender()
        self.destroy()

# ========== 统一任务管理器 ==========
class TaskManager:
    """统一任务管理器：基于线程池的异步任务调度，支持成功/失败回调"""
    def __init__(self, app):
        self.app = app
        self.executor = ThreadPoolExecutor(max_workers=4)
        self._shutdown = False

    def submit(self, func, on_success=None, on_error=None, *args, **kwargs):
        def wrapper():
            try:
                result = func(*args, **kwargs)
                if on_success:
                    self.app.after(0, lambda: on_success(result))
            except Exception as e:
                if on_error:
                    self.app.after(0, lambda: on_error(e))
                else:
                    self.app.after(0, lambda: self._default_error_handler(e))
        self.executor.submit(wrapper)

    def _default_error_handler(self, e):
        if hasattr(self.app, 'tool_out'):
            self.app.tool_out.insert(tk.END, f"❌ 后台任务异常: {e}\n")
            self.app.tool_out.see(tk.END)

    def shutdown(self):
        self._shutdown = True
        self.executor.shutdown(wait=False)

# ========== 主应用程序 ==========
class App(tk.Frame):
    """主应用程序：ROS2 仿真车辆管理工具的 GUI 主窗口"""
    def __init__(self, master):
        super().__init__(master)
        self.master = master
        master.title("ROS2 Boonray仿真车辆管理 v7.5 (Ubuntu)")
        master.geometry("1300x900")
        master.minsize(1100, 750)
        self.cfg = {k: tk.StringVar(value=v) for k, v in ROS2_DEFAULT.items()}

        self._current_theme = "light"
        self._theme = ThemeManager.get(self._current_theme)
        master.configure(bg=self._theme["bg"])

        self.task_mgr = TaskManager(self)

        self._monitor_running = False
        self._monitor_after_id = None
        self._container_tab_loaded = False
        self._auto_refresh_id = None
        self._refresh_timer = None

        self._build_account_toolbar()
        self._style = ttk.Style()
        self._apply_ttk_theme()
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True)
        self._build_tabs()
        master.protocol("WM_DELETE_WINDOW", self.on_closing)
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_change)

        self.after(100, self.refresh_script_list)
        self.after(100, self.refresh_container_list)
        self.after(100, self.refresh_images_list)

    # -------------------- 主题 --------------------
    def _apply_ttk_theme(self):
        t = self._theme
        try:
            self._style.theme_use("alt")
        except:
            self._style.theme_use("default")
        self._style.configure(".", background=t["bg"], foreground=t["fg"])
        self._style.configure("TFrame", background=t["frame_bg"])
        self._style.configure("TLabelframe", background=t["labelframe_bg"], foreground=t["labelframe_fg"])
        self._style.configure("TLabelframe.Label", background=t["labelframe_bg"], foreground=t["labelframe_fg"])
        self._style.configure("TButton", background=t["button_bg"], foreground=t["button_fg"])
        self._style.map("TButton", background=[("active", t["button_active_bg"])])
        self._style.configure("TEntry", fieldbackground=t["entry_bg"], foreground=t["entry_fg"])
        self._style.configure("TCombobox", fieldbackground=t["entry_bg"], foreground=t["entry_fg"])
        self._style.map("TCombobox", fieldbackground=[("readonly", t["entry_bg"])], foreground=[("readonly", t["entry_fg"])])
        self._style.configure("TNotebook", background=t["notebook_bg"])
        self._style.configure("TNotebook.Tab", background=t["notebook_tab_bg"], foreground=t["notebook_tab_fg"])
        self._style.map("TNotebook.Tab", background=[("selected", t["notebook_active_bg"])], foreground=[("selected", t["notebook_active_fg"])])
        self._style.configure("Treeview", background=t["tree_bg"], foreground=t["tree_fg"], fieldbackground=t["tree_bg"])
        self._style.configure("Treeview.Heading", background=t["tree_heading_bg"], foreground=t["tree_heading_fg"])
        self._style.map("Treeview", background=[("selected", t["tree_selected_bg"])], foreground=[("selected", t["tree_selected_fg"])])
        self._style.configure("TScrollbar", background=t["scrollbar_bg"], troughcolor=t["bg"])
        self._style.configure("TRadiobutton", background=t["frame_bg"], foreground=t["fg"])
        self._style.configure("TCheckbutton", background=t["frame_bg"], foreground=t["fg"])
        self._style.configure("TLabel", background=t["frame_bg"], foreground=t["fg"])
        self._style.configure("TSeparator", background=t["separator"])
        self._style.configure("TProgressbar", background=t["accent"], troughcolor=t["bg"])
        self._style.configure("Status.TLabel", background=t["status_bg"], foreground=t["status_fg"])
        self._style.configure("Toolbar.TLabel", background=t["toolbar_bg"], foreground=t["toolbar_fg"])
        self._style.configure("Toolbar.TButton", background=t["toolbar_bg"], foreground=t["toolbar_fg"])
        self._style.map("Toolbar.TButton", background=[("active", t["button_active_bg"])])
        self._style.configure("Title.TLabel", background=t["bg"], foreground=t["title_fg"])
        self._style.configure("Subtitle.TLabel", background=t["bg"], foreground=t["subtitle_fg"])
        self._style.configure("Hint.TLabel", background=t["bg"], foreground=t["hint_fg"])
        self._style.configure("Code.TLabel", background=t["code_bg"], foreground=t["code_fg"])
        self._style.configure("Accent.TLabel", background=t["accent_light"], foreground=t["accent"])
        self._style.configure("Success.TLabel", foreground=t["success"])
        self._style.configure("Warning.TLabel", foreground=t["warning"])
        self._style.configure("Error.TLabel", foreground=t["error"])

    def toggle_theme(self):
        if not self.winfo_exists():
            return
        self._current_theme = "dark" if self._current_theme == "light" else "light"
        self._theme = ThemeManager.get(self._current_theme)
        self.master.configure(bg=self._theme["bg"])
        self._apply_ttk_theme()
        self._refresh_all_widget_colors()
        theme_icon = "◐" if self._current_theme == "light" else "☀️"
        theme_text = f"{theme_icon} 深色模式" if self._current_theme == "light" else f"{theme_icon} 浅色模式"
        self.theme_btn.config(text=theme_text)

    def _refresh_all_widget_colors(self):
        t = self._theme
        for tab_frame in self.tabs.values():
            self._apply_theme_to_widget(tab_frame, t)
        self._apply_theme_to_widget(self, t)

    def _apply_theme_to_widget(self, widget, t):
        try:
            if isinstance(widget, (tk.Toplevel, tk.Tk)):
                widget.configure(bg=t["bg"])
            elif isinstance(widget, tk.Frame):
                widget.configure(bg=t["frame_bg"])
            elif isinstance(widget, tk.LabelFrame):
                widget.configure(bg=t["labelframe_bg"], fg=t["labelframe_fg"])
            elif isinstance(widget, tk.Label):
                widget.configure(bg=t["bg"], fg=t["fg"])
            elif isinstance(widget, tk.Button):
                widget.configure(bg=t["button_bg"], fg=t["button_fg"], activebackground=t["button_active_bg"], activeforeground=t["button_fg"])
            elif isinstance(widget, tk.Entry):
                widget.configure(bg=t["entry_bg"], fg=t["entry_fg"], insertbackground=t["fg"])
            elif isinstance(widget, (tk.Text, scrolledtext.ScrolledText)):
                widget.configure(bg=t["text_bg"], fg=t["text_fg"], insertbackground=t["fg"])
            elif isinstance(widget, tk.Listbox):
                widget.configure(bg=t["tree_bg"], fg=t["tree_fg"], selectbackground=t["tree_selected_bg"], selectforeground=t["tree_selected_fg"])
            elif isinstance(widget, tk.Canvas):
                widget.configure(bg=t["frame_bg"], highlightbackground=t["border"])
            elif isinstance(widget, tk.Checkbutton):
                widget.configure(bg=t["frame_bg"], fg=t["fg"], selectcolor=t["entry_bg"])
            elif isinstance(widget, tk.Radiobutton):
                widget.configure(bg=t["frame_bg"], fg=t["fg"], selectcolor=t["entry_bg"])
            for child in widget.winfo_children():
                self._apply_theme_to_widget(child, t)
        except Exception:
            pass

    # -------------------- 工具栏 --------------------
    def _build_account_toolbar(self):
        t = self._theme
        toolbar = tk.Frame(self.master, bg=t["toolbar_bg"], height=36)
        toolbar.pack(side=tk.TOP, fill=tk.X)
        toolbar.pack_propagate(False)

        left_frame = tk.Frame(toolbar, bg=t["toolbar_bg"])
        left_frame.pack(side=tk.LEFT, padx=8)

        # 注意：控件文本只能用 BMP 字符（中文/✅/☀️/◐ 等）。
        # 不要使用货车、月亮、火箭等非 BMP emoji（码位 > U+FFFF，即 4 字节 UTF-8 表情）：
        # Tk 8.6.12 渲染这类字符后会触发后续控件字体分配的段错误（已实测定位，
        # 与控件创建顺序、线程无关，崩溃点在 Tk_AllocFontFromObj 的 C 层）。
        app_label = tk.Label(left_frame, text=" ROS2 仿真车辆管理工具", bg=t["toolbar_bg"], fg=t["toolbar_fg"], font=("Arial", 11, "bold"))
        app_label.pack(side=tk.LEFT, padx=(0, 15))

        right_frame = tk.Frame(toolbar, bg=t["toolbar_bg"])
        right_frame.pack(side=tk.RIGHT, padx=8)

        theme_icon = "◐" if self._current_theme == "light" else "☀️"
        theme_text = f"{theme_icon} 深色模式" if self._current_theme == "light" else f"{theme_icon} 浅色模式"
        self.theme_btn = tk.Button(right_frame, text=theme_text, command=self.toggle_theme,
                                   bg=t["toolbar_bg"], fg=t["toolbar_fg"], font=("Arial", 9),
                                   bd=0, activebackground=t["button_active_bg"], activeforeground=t["toolbar_fg"],
                                   cursor="hand2", padx=10, pady=2)
        self.theme_btn.pack(side=tk.RIGHT, padx=3)

    # -------------------- 标签页构建 --------------------
    def _build_tabs(self):
        tab_names = ["生成脚本","脚本执行","容器管理","监控面板","镜像管理","工具箱"]
        self.tabs = {}
        for name in tab_names:
            self.tabs[name] = tk.Frame(self.notebook, bg=self._theme["bg"])
            self.notebook.add(self.tabs[name], text=name)
        self._build_generate_tab()
        self._build_scripts_tab()
        self._build_containers_tab()
        self._build_monitor_tab()
        self._build_images_tab()
        self._build_toolbox_tab()

    def _build_generate_tab(self):
        t = self.tabs["生成脚本"]
        ros2_frame = tk.LabelFrame(t, text=" ROS2 脚本生成 ", bg=self._theme["labelframe_bg"],
                                    fg=self._theme["labelframe_fg"], font=("Arial", 11, "bold"),
                                    padx=10, pady=10, relief="groove", bd=2)
        ros2_frame.pack(fill=tk.X, padx=10, pady=10)
        self._build_ros2_generate_panel(ros2_frame)
        self._add_copyright_place(t)

    def _build_ros2_generate_panel(self, parent):
        t = self._theme
        row = 0
        fields = [
            ("Launch目录:", "launch_dir", self._browse_dir),
            ("脚本输出:", "scripts_dir", self._browse_dir),
            ("日志目录:", "logs_dir", self._browse_dir),
            ("宿主机install:", "host_install", self._browse_dir),
            ("容器内挂载:", "container_install", None),
            ("Bag存储:", "bag_storage", self._browse_dir),
            ("容器内Bag路径:", "container_bag_path", None)
        ]
        for label, key, cmd in fields:
            lbl = tk.Label(parent, text=label, bg=t["labelframe_bg"], fg=t["fg"], font=("Arial", 10))
            lbl.grid(row=row, column=0, sticky='w', pady=3, padx=(0, 5))
            e = ttk.Entry(parent, textvariable=self.cfg[key], width=70)
            e.grid(row=row, column=1, padx=5, pady=3, sticky='ew')
            if cmd:
                ttk.Button(parent, text="浏览", command=lambda k=key: cmd(k)).grid(row=row, column=2, padx=2)
                ttk.Button(parent, text="重置", command=lambda k=key: self.cfg[k].set(ROS2_DEFAULT[k])).grid(row=row, column=3, padx=2)
            row += 1
        lbl_img = tk.Label(parent, text="Docker镜像:", bg=t["labelframe_bg"], fg=t["fg"], font=("Arial", 10))
        lbl_img.grid(row=row, column=0, sticky='w', pady=3, padx=(0, 5))
        self.image_combo = ttk.Combobox(parent, textvariable=self.cfg["docker_image"], width=67)
        self.image_combo.grid(row=row, column=1, padx=5, pady=3, sticky='ew')
        ttk.Button(parent, text="刷新镜像", command=self.refresh_images_list).grid(row=row, column=2, padx=2)

        # 生成按钮（行号调整，删除了GPU复选框）
        ttk.Button(parent, text="生成 ROS2 脚本", command=self.generate_scripts_ros2).grid(row=row+1, column=0, columnspan=4, pady=12)
        self.gen_status = tk.StringVar(value="就绪")
        status_lbl = tk.Label(parent, textvariable=self.gen_status, relief=tk.SUNKEN, anchor='w',
                              bg=t["status_bg"], fg=t["status_fg"], font=("Arial", 9))
        status_lbl.grid(row=row+2, column=0, columnspan=4, sticky='ew', ipady=2)
        parent.columnconfigure(1, weight=1)

    def _build_scripts_tab(self):
        tab = self.tabs["脚本执行"]
        t = self._theme

        top_frame = tk.Frame(tab, bg=t["bg"])
        top_frame.pack(fill=tk.X, pady=8, padx=10)
        tk.Label(top_frame, text="脚本目录:", bg=t["bg"], fg=t["fg"], font=("Arial", 10)).pack(side=tk.LEFT, padx=(0, 5))
        self.script_dir_entry = ttk.Entry(top_frame, textvariable=self.cfg["scripts_dir"], width=60)
        self.script_dir_entry.pack(side=tk.LEFT, padx=5)
        ttk.Button(top_frame, text="浏览", command=self.browse_script_dir).pack(side=tk.LEFT, padx=3)
        ttk.Button(top_frame, text="刷新列表", command=self.refresh_script_list).pack(side=tk.LEFT, padx=3)

        main_pane = ttk.PanedWindow(tab, orient=tk.HORIZONTAL)
        main_pane.pack(fill=tk.BOTH, expand=True, pady=5, padx=10)

        left_frame = tk.LabelFrame(main_pane, text=" 可执行脚本 (多选) ", bg=t["labelframe_bg"],
                                    fg=t["labelframe_fg"], font=("Arial", 10, "bold"), padx=8, pady=8, relief="groove", bd=2)
        main_pane.add(left_frame, weight=2)
        self.script_list = tk.Listbox(left_frame, selectmode=tk.MULTIPLE, height=15,
                                       bg=t["tree_bg"], fg=t["tree_fg"], font=("Arial", 10),
                                       selectbackground=t["tree_selected_bg"], selectforeground=t["tree_selected_fg"],
                                       relief="flat", highlightthickness=1, highlightcolor=t["border"])
        self.script_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar = ttk.Scrollbar(left_frame, orient=tk.VERTICAL, command=self.script_list.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.script_list.config(yscrollcommand=scrollbar.set)

        right_frame = tk.LabelFrame(main_pane, text=" 操作 ", bg=t["labelframe_bg"],
                                     fg=t["labelframe_fg"], font=("Arial", 10, "bold"), padx=8, pady=8, relief="groove", bd=2)
        main_pane.add(right_frame, weight=1)

        btn_frame1 = tk.Frame(right_frame, bg=t["labelframe_bg"])
        btn_frame1.pack(fill=tk.X, pady=5)
        ttk.Button(btn_frame1, text="全选", command=self._select_all_scripts).pack(side=tk.LEFT, padx=3)
        ttk.Button(btn_frame1, text="反选", command=self._invert_script_selection).pack(side=tk.LEFT, padx=3)
        ttk.Button(btn_frame1, text="取消", command=self._clear_script_selection).pack(side=tk.LEFT, padx=3)

        mode_frame = tk.LabelFrame(right_frame, text=" 执行模式 ", bg=t["labelframe_bg"],
                                    fg=t["labelframe_fg"], font=("Arial", 9, "bold"), padx=8, pady=8, relief="groove", bd=2)
        mode_frame.pack(fill=tk.X, pady=10)
        self.exec_mode = tk.StringVar(value="顺序")
        tk.Radiobutton(mode_frame, text="顺序执行", variable=self.exec_mode, value="顺序",
                    bg=t["labelframe_bg"], fg=t["fg"], font=("Arial", 10),
                    selectcolor=t["entry_bg"], activebackground=t["labelframe_bg"],
                    activeforeground=t["accent"]).pack(anchor=tk.W, pady=2)
        tk.Radiobutton(mode_frame, text="并行执行", variable=self.exec_mode, value="并行",
                    bg=t["labelframe_bg"], fg=t["fg"], font=("Arial", 10),
                    selectcolor=t["entry_bg"], activebackground=t["labelframe_bg"],
                    activeforeground=t["accent"]).pack(anchor=tk.W, pady=2)

        ttk.Button(right_frame, text="执行选中", command=self.execute_scripts, width=18).pack(pady=8)
        ttk.Button(right_frame, text="关闭所有rviz", command=self.kill_all_rviz, width=18).pack(pady=5)

        bottom_frame = tk.LabelFrame(tab, text=" 执行输出 ", bg=t["labelframe_bg"],
                                      fg=t["labelframe_fg"], font=("Arial", 10, "bold"), padx=8, pady=8, relief="groove", bd=2)
        bottom_frame.pack(fill=tk.BOTH, expand=True, pady=8, padx=10)
        self.script_out = scrolledtext.ScrolledText(bottom_frame, height=8, wrap=tk.WORD,
                                                     bg=t["text_bg"], fg=t["text_fg"], font=("Consolas", 10),
                                                     insertbackground=t["fg"])
        self.script_out.pack(fill=tk.BOTH, expand=True)
        ttk.Button(bottom_frame, text="清除", command=lambda: self.script_out.delete(1.0, tk.END)).pack(pady=3)

        self._add_copyright_place(tab)

    def _build_containers_tab(self):
        t = self.tabs["容器管理"]
        th = self._theme

        info = tk.Frame(t, bg=th["bg"])
        info.pack(fill=tk.X, pady=8, padx=10)
        self.container_stat = tk.Label(info, text="容器统计: 加载中...", font=('Arial', 10, 'bold'),
                                        fg=th["accent"], bg=th["bg"])
        self.container_stat.pack(side=tk.LEFT)
        ttk.Button(info, text="资源限制设置", command=self.set_resource_limits_optimized).pack(side=tk.LEFT, padx=8)

        ctrl = tk.Frame(t, bg=th["bg"])
        ctrl.pack(fill=tk.X, pady=5, padx=10)
        # 自动刷新复选框
        self.auto_refresh_var = tk.BooleanVar(value=False)
        auto_refresh_cb = ttk.Checkbutton(ctrl, text="自动刷新", variable=self.auto_refresh_var,
                                          command=self.toggle_auto_refresh)
        auto_refresh_cb.pack(side=tk.LEFT, padx=3)

        for text, cmd in [("刷新列表", self.refresh_container_list), ("停止选中", self.stop_selected),
                          ("停止所有ROS2容器", self.stop_all_ros2_containers),
                          ("普通进入", lambda: self.enter_container("normal")), ("Root进入", lambda: self.enter_container("root"))]:
            ttk.Button(ctrl, text=text, command=cmd).pack(side=tk.LEFT, padx=3)

        adv = tk.LabelFrame(t, text=" 高级操作 (单个容器) ", bg=th["labelframe_bg"],
                             fg=th["labelframe_fg"], font=("Arial", 10, "bold"), padx=8, pady=8, relief="groove", bd=2)
        adv.pack(fill=tk.X, pady=8, padx=10)
        ttk.Button(adv, text="打开RViz2", command=self.open_rviz2).pack(side=tk.LEFT, padx=3)
        ttk.Button(adv, text="节点管理", command=self.ros_nodes).pack(side=tk.LEFT, padx=3)
        ttk.Button(adv, text="话题管理", command=self.topic_management).pack(side=tk.LEFT, padx=3)
        ttk.Button(adv, text="模拟反馈", command=self.sim_feedback_enhanced).pack(side=tk.LEFT, padx=3)
        ttk.Button(adv, text="拷贝Bag", command=self.copy_bag).pack(side=tk.LEFT, padx=3)

        paned = ttk.PanedWindow(t, orient=tk.VERTICAL)
        paned.pack(fill=tk.BOTH, expand=True, pady=5, padx=10)

        top_frame = tk.Frame(paned, bg=th["bg"])
        paned.add(top_frame, weight=1)
        container_frame = tk.LabelFrame(top_frame, text=" 容器列表（运行中） ", bg=th["labelframe_bg"],
                                         fg=th["labelframe_fg"], font=("Arial", 10, "bold"), padx=8, pady=8, relief="groove", bd=2)
        container_frame.pack(fill=tk.BOTH, expand=True, pady=2)
        self.container_tree = ttk.Treeview(container_frame, columns=("name","status","image","created"), show="headings", height=12)
        for col,w in [("name",140),("status",200),("image",250),("created",200)]:
            self.container_tree.heading(col, text=col)
            self.container_tree.column(col, width=w)
        self.container_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ttk.Scrollbar(container_frame, orient=tk.VERTICAL, command=self.container_tree.yview).pack(side=tk.RIGHT, fill=tk.Y)
        self.container_tree.config(yscrollcommand=lambda *a: None)

        bottom_frame = tk.LabelFrame(paned, text=" 操作输出 ", bg=th["labelframe_bg"],
                                      fg=th["labelframe_fg"], font=("Arial", 10, "bold"), padx=8, pady=8, relief="groove", bd=2)
        paned.add(bottom_frame, weight=1)
        self.container_out = scrolledtext.ScrolledText(bottom_frame, height=6, wrap=tk.WORD,
                                                        bg=th["text_bg"], fg=th["text_fg"], font=("Consolas", 10),
                                                        insertbackground=th["fg"])
        self.container_out.pack(fill=tk.BOTH, expand=True)
        ttk.Button(bottom_frame, text="清除", command=lambda: self.container_out.delete(1.0, tk.END)).pack(pady=3)
        self._add_copyright_place(t)

    # 自动刷新控制方法
    def toggle_auto_refresh(self):
        if self.auto_refresh_var.get():
            self._start_auto_refresh()
        else:
            self._stop_auto_refresh()

    def _start_auto_refresh(self):
        if hasattr(self, '_auto_refresh_id') and self._auto_refresh_id:
            self.after_cancel(self._auto_refresh_id)
        self._auto_refresh_loop()

    def _auto_refresh_loop(self):
        if not self.auto_refresh_var.get():
            return
        # 仅当当前选中的标签页是“容器管理”时才刷新
        current_tab = self.notebook.select()
        container_tab = self.tabs["容器管理"]
        if str(container_tab) == current_tab:
            self.refresh_container_list()
        self._auto_refresh_id = self.after(3000, self._auto_refresh_loop)

    def _stop_auto_refresh(self):
        if hasattr(self, '_auto_refresh_id') and self._auto_refresh_id:
            self.after_cancel(self._auto_refresh_id)
            self._auto_refresh_id = None

    def _build_monitor_tab(self):
        t = self.tabs["监控面板"]
        th = self._theme

        sys_frame = tk.LabelFrame(t, text=" 系统概览 ", bg=th["labelframe_bg"],
                                   fg=th["labelframe_fg"], font=("Arial", 10, "bold"), padx=8, pady=8, relief="groove", bd=2)
        sys_frame.pack(fill=tk.X, pady=8, padx=10)
        self.sys_text = scrolledtext.ScrolledText(sys_frame, height=10, wrap=tk.WORD, font=("Consolas", 10),
                                                   bg=th["text_bg"], fg=th["text_fg"], insertbackground=th["fg"])
        self.sys_text.pack(fill=tk.BOTH, expand=True)

        proc_frame = tk.LabelFrame(t, text=" 进程列表 (按CPU%排序 Top 20) ", bg=th["labelframe_bg"],
                                    fg=th["labelframe_fg"], font=("Arial", 10, "bold"), padx=8, pady=8, relief="groove", bd=2)
        proc_frame.pack(fill=tk.BOTH, expand=True, pady=8, padx=10)

        btn_frame = tk.Frame(proc_frame, bg=th["labelframe_bg"])
        btn_frame.pack(fill=tk.X, pady=5)
        ttk.Button(btn_frame, text="结束选中进程", command=self.kill_selected_process).pack(side=tk.LEFT, padx=3)
        ttk.Button(btn_frame, text="刷新", command=self._refresh_monitor).pack(side=tk.LEFT, padx=3)

        self.proc_tree = ttk.Treeview(proc_frame, columns=("pid","user","cpu","mem","cmd"), show="headings", height=15)
        self.proc_tree.heading("pid", text="PID")
        self.proc_tree.heading("user", text="用户")
        self.proc_tree.heading("cpu", text="CPU%")
        self.proc_tree.heading("mem", text="MEM%")
        self.proc_tree.heading("cmd", text="命令")
        self.proc_tree.column("pid", width=70, anchor='center')
        self.proc_tree.column("user", width=100)
        self.proc_tree.column("cpu", width=60, anchor='center')
        self.proc_tree.column("mem", width=60, anchor='center')
        self.proc_tree.column("cmd", width=400)
        self.proc_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar = ttk.Scrollbar(proc_frame, orient=tk.VERTICAL, command=self.proc_tree.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.proc_tree.config(yscrollcommand=scrollbar.set)

        self.proc_menu = tk.Menu(self.proc_tree, tearoff=0)
        self.proc_menu.add_command(label="结束进程", command=self.kill_selected_process)
        self.proc_tree.bind("<Button-3>", self.show_proc_context_menu)

    def _build_images_tab(self):
        t = self.tabs["镜像管理"]
        th = self._theme
        self.images_tree = ttk.Treeview(t, columns=("image",), show="headings", height=12)
        self.images_tree.heading("image", text="镜像名称")
        self.images_tree.column("image", width=600)
        self.images_tree.pack(fill=tk.BOTH, expand=True, pady=8, padx=10)
        ttk.Scrollbar(t, orient=tk.VERTICAL, command=self.images_tree.yview).pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 10))

        add = tk.LabelFrame(t, text=" 从tar导入 ", bg=th["labelframe_bg"],
                             fg=th["labelframe_fg"], font=("Arial", 10, "bold"), padx=8, pady=8, relief="groove", bd=2)
        add.pack(fill=tk.X, pady=8, padx=10)
        self.image_tar = tk.StringVar()
        ttk.Entry(add, textvariable=self.image_tar, width=60).pack(side=tk.LEFT, padx=5, fill=tk.X, expand=True)
        ttk.Button(add, text="浏览", command=lambda: self.image_tar.set(filedialog.askopenfilename(filetypes=[("Tar","*.tar")]))).pack(side=tk.LEFT, padx=3)
        ttk.Button(add, text="导入", command=self.import_image).pack(side=tk.LEFT, padx=3)

        btnf = tk.Frame(t, bg=th["bg"])
        btnf.pack(fill=tk.X, pady=8, padx=10)
        ttk.Button(btnf, text="删除选中", command=self.delete_image).pack(side=tk.LEFT, padx=3)
        ttk.Button(btnf, text="刷新列表", command=self.refresh_images_list).pack(side=tk.LEFT, padx=3)
        self._add_copyright_place(t)

    def _build_toolbox_tab(self):
        t = self.tabs["工具箱"]
        th = self._theme

        # 主面板：左右分割
        main_pane = ttk.PanedWindow(t, orient=tk.HORIZONTAL)
        main_pane.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)
        left_frame = tk.Frame(main_pane, bg=th["bg"])
        main_pane.add(left_frame, weight=3)

        # 左侧区域（可滚动）
        left_canvas = tk.Canvas(left_frame, bg=th["bg"], highlightthickness=0)
        left_scroll = ttk.Scrollbar(left_frame, orient=tk.VERTICAL, command=left_canvas.yview)
        left_canvas.configure(yscrollcommand=left_scroll.set)
        left_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        left_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        left_inner = tk.Frame(left_canvas, bg=th["bg"])
        left_canvas.create_window((0, 0), window=left_inner, anchor="nw")
        left_inner.bind("<Configure>", lambda e: left_canvas.configure(scrollregion=left_canvas.bbox("all")))

        # 系统工具
        sys_frame = tk.LabelFrame(left_inner, text=" ⚙ 系统工具 ", bg=th["labelframe_bg"],
                                   fg=th["labelframe_fg"], font=("Arial", 10, "bold"),
                                   padx=8, pady=8, relief="groove", bd=2)
        sys_frame.pack(fill=tk.X, pady=(0, 10), padx=5)
        sys_tools = [
            ("一键换源", self.change_software_source),
            ("BleachBit", self.install_bleachbit),
            ("GNOME Tweaks", self.install_gnome_tweaks),
            ("Synaptic", self.install_synaptic),
            ("ToDesk", self.install_todesk),
            ("Wine", self.install_wine),
            ("向日葵", self.install_sunlogin),
            ("已安装软件列表", self.show_installed_software),
            ("卸载软件", self.uninstall_software),
        ]
        for i, (text, cmd) in enumerate(sys_tools):
            row = i // 3
            col = i % 3
            btn = tk.Button(sys_frame, text=text, command=cmd, width=18,
                            bg=th["button_bg"], fg=th["button_fg"],
                            activebackground=th["button_active_bg"], activeforeground=th["button_fg"])
            btn.grid(row=row, column=col, padx=4, pady=4, sticky='ew')
        for col in range(3):
            sys_frame.columnconfigure(col, weight=1)

        # 软件安装（使用 Notebook）
        software_frame = tk.LabelFrame(left_inner, text=" ▣ 软件安装 ", bg=th["labelframe_bg"],
                                        fg=th["labelframe_fg"], font=("Arial", 10, "bold"),
                                        padx=8, pady=8, relief="groove", bd=2)
        software_frame.pack(fill=tk.BOTH, expand=True, pady=5, padx=5)

        sw_notebook = ttk.Notebook(software_frame)
        sw_notebook.pack(fill=tk.BOTH, expand=True)

        categories = {
            "1️⃣ 日常办公/轻度学习": [
                ("Chrome", self.install_chrome),
                ("Firefox", self.install_firefox),
                ("Flameshot", self.install_flameshot),
                ("LibreOffice", self.install_libreoffice),
                ("VLC", self.install_vlc),
                ("WPS", self.install_wps),
            ],
            "2️⃣ 软件开发": [
                ("btop", self.install_btop),
                ("Docker", self.install_docker),
                ("fzf", self.install_fzf),
                ("Git", self.install_git),
                ("htop", self.install_htop),
                ("ripgrep", self.install_ripgrep),
                ("Terminator", self.install_terminator_only),
                ("tmux", self.install_tmux),
                ("VS Code", self.install_vscode),
            ],
            "3️⃣ 机器人/ROS 开发": [
                ("Foxglove", self.install_foxglove),
                ("ROS2 Humble", self.install_ros),
            ],
            "4️⃣ 创意设计": [
                ("Blender", self.install_blender),
                ("GIMP", self.install_gimp),
                ("Inkscape", self.install_inkscape),
                ("Krita", self.install_krita),
                ("OBS Studio", self.install_obs_studio),
                ("Shotcut", self.install_shotcut),
                ("SimpleScreenRecorder", self.install_simplescreenrecorder),
            ],
        }
        for cat_name, items in categories.items():
            items_sorted = sorted(items, key=lambda x: x[0])
            frame = tk.Frame(sw_notebook, bg=th["bg"])
            sw_notebook.add(frame, text=cat_name)
            for i, (text, cmd) in enumerate(items_sorted):
                row = i // 3
                col = i % 3
                btn = tk.Button(frame, text=text, command=cmd, width=18,
                                bg=th["button_bg"], fg=th["button_fg"],
                                activebackground=th["button_active_bg"], activeforeground=th["button_fg"])
                btn.grid(row=row, column=col, padx=4, pady=4, sticky='ew')
            for col in range(3):
                frame.columnconfigure(col, weight=1)

        # ========== 新增：红绿灯模拟器面板 ==========
        traffic_frame = tk.LabelFrame(left_inner, text=" ◉ 红绿灯模拟器 ", bg=th["labelframe_bg"],
                                       fg=th["labelframe_fg"], font=("Arial", 10, "bold"),
                                       padx=8, pady=8, relief="groove", bd=2)
        traffic_frame.pack(fill=tk.X, pady=(0,10), padx=5)

        btn_traffic = tk.Button(traffic_frame, text="红绿灯实时数据", command=self.open_traffic_light_dialog,
                                bg=th["button_bg"], fg=th["button_fg"],
                                activebackground=th["button_active_bg"], activeforeground=th["button_fg"])
        btn_traffic.pack(pady=5)

        # ===========================================

        # 右侧：批量控制等
        right_frame = tk.LabelFrame(main_pane, text=" 批量控制 ", bg=th["labelframe_bg"],
                                     fg=th["labelframe_fg"], font=("Arial", 10, "bold"),
                                     padx=8, pady=8, relief="groove", bd=2)
        main_pane.add(right_frame, weight=1)

        # 第一行：两个按钮（扫描启动 + 停止所有）
        row1 = tk.Frame(right_frame, bg=th["labelframe_bg"])
        row1.pack(fill=tk.X, pady=3)
        btn_start = tk.Button(row1, text="扫描并启动多车(ROS2)", command=self.batch_start_gui_ros2,
                              bg=th["button_bg"], fg=th["button_fg"],
                              activebackground=th["button_active_bg"], activeforeground=th["button_fg"])
        btn_start.pack(side=tk.LEFT, padx=2, fill=tk.X, expand=True)
        btn_stop_all = tk.Button(row1, text="停止所有ROS2容器", command=self.stop_all_ros2_containers,
                                 bg=th["button_bg"], fg=th["button_fg"],
                                 activebackground=th["button_active_bg"], activeforeground=th["button_fg"])
        btn_stop_all.pack(side=tk.LEFT, padx=2, fill=tk.X, expand=True)

        # 第二行：两个按钮（移除GPU参数 + 同步容器时间）
        row2 = tk.Frame(right_frame, bg=th["labelframe_bg"])
        row2.pack(fill=tk.X, pady=3)
        btn_remove_gpu = tk.Button(row2, text="移除所有ROS2启动脚本中的GPU参数", command=self.remove_gpu_from_scripts_ros2,
                                   bg=th["button_bg"], fg=th["button_fg"],
                                   activebackground=th["button_active_bg"], activeforeground=th["button_fg"])
        btn_remove_gpu.pack(side=tk.LEFT, padx=2, fill=tk.X, expand=True)
        btn_sync = tk.Button(row2, text="一键同步所有容器时间", command=self.sync_time_to_all_containers,
                             bg=th["button_bg"], fg=th["button_fg"],
                             activebackground=th["button_active_bg"], activeforeground=th["button_fg"])
        btn_sync.pack(side=tk.LEFT, padx=2, fill=tk.X, expand=True)

        sep = tk.Frame(right_frame, bg=th["separator"], height=1)
        sep.pack(fill=tk.X, pady=8)

        # 环境切换
        env_frame = tk.LabelFrame(right_frame, text=" 环境切换 ", bg=th["labelframe_bg"],
                                   fg=th["labelframe_fg"], font=("Arial", 9, "bold"),
                                   padx=8, pady=8, relief="groove", bd=2)
        env_frame.pack(fill=tk.X, pady=5)

        cert_row = tk.Frame(env_frame, bg=th["labelframe_bg"])
        cert_row.pack(fill=tk.X, pady=2)
        tk.Label(cert_row, text="证书:", width=6, bg=th["labelframe_bg"], fg=th["fg"], font=("Arial", 9)).pack(side=tk.LEFT)
        tk.Button(cert_row, text="切换106证书", command=lambda: self._copy_certificates("106证书"), width=18,
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).pack(side=tk.LEFT, padx=2)
        tk.Button(cert_row, text="切换139证书", command=lambda: self._copy_certificates("139证书"), width=18,
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).pack(side=tk.LEFT, padx=2)
        # 新增 192 证书按钮
        tk.Button(cert_row, text="切换192证书", command=lambda: self._copy_certificates("192证书"), width=18,
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).pack(side=tk.LEFT, padx=2)

        cloud_row = tk.Frame(env_frame, bg=th["labelframe_bg"])
        cloud_row.pack(fill=tk.X, pady=2)
        tk.Label(cloud_row, text="云配置:", width=6, bg=th["labelframe_bg"], fg=th["fg"], font=("Arial", 9)).pack(side=tk.LEFT)
        tk.Button(cloud_row, text="切换106云配置", command=lambda: self.switch_cloud_config("106"), width=18,
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).pack(side=tk.LEFT, padx=2)
        tk.Button(cloud_row, text="切换139云配置", command=lambda: self.switch_cloud_config("139"), width=18,
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).pack(side=tk.LEFT, padx=2)
        # 新增 192 云配置按钮
        tk.Button(cloud_row, text="切换192云配置", command=lambda: self.switch_cloud_config("192"), width=18,
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).pack(side=tk.LEFT, padx=2)

        sep2 = tk.Frame(right_frame, bg=th["separator"], height=1)
        sep2.pack(fill=tk.X, pady=8)

        # 文件夹同步
        sync_frame = tk.LabelFrame(right_frame, text=" 文件夹同步 ", bg=th["labelframe_bg"],
                                    fg=th["labelframe_fg"], font=("Arial", 9, "bold"),
                                    padx=8, pady=8, relief="groove", bd=2)
        sync_frame.pack(fill=tk.X, pady=5)
        tk.Button(sync_frame, text="同步 mock_truck", command=self.sync_mock_truck, width=28,
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).pack(pady=2)
        tk.Button(sync_frame, text="同步 simulation_launches", command=self.sync_simulation_launches, width=28,
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).pack(pady=2)

        # 清空数据
        clean_frame = tk.LabelFrame(right_frame, text=" 清空数据 ", bg=th["labelframe_bg"],
                                     fg=th["labelframe_fg"], font=("Arial", 9, "bold"),
                                     padx=8, pady=8, relief="groove", bd=2)
        clean_frame.pack(fill=tk.X, pady=5)

        tk.Button(clean_frame, text="清空Bag包", command=self.clean_bag_files, width=28,
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).grid(row=0, column=0, padx=2, pady=2, sticky="ew")
        tk.Button(clean_frame, text="清空Log日志", command=self.clean_log_files, width=28,
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).grid(row=0, column=1, padx=2, pady=2, sticky="ew")
        tk.Button(clean_frame, text="打开Bag文件夹", command=self.open_bag_folder, width=28,
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).grid(row=1, column=0, padx=2, pady=2, sticky="ew")
        tk.Button(clean_frame, text="打开Log文件夹", command=self.open_log_folder, width=28,
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).grid(row=1, column=1, padx=2, pady=2, sticky="ew")
        clean_frame.columnconfigure(0, weight=1)
        clean_frame.columnconfigure(1, weight=1)

        # 安装日志区域（底部）
        out_frame = tk.LabelFrame(t, text=" 安装日志 ", bg=th["labelframe_bg"],
                                   fg=th["labelframe_fg"], font=("Arial", 10, "bold"),
                                   padx=8, pady=8, relief="groove", bd=2)
        out_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)
        self.tool_out = scrolledtext.ScrolledText(out_frame, height=8, wrap=tk.WORD,
                                                   bg=th["text_bg"], fg=th["text_fg"], font=("Consolas", 10),
                                                   insertbackground=th["fg"])
        self.tool_out.pack(fill=tk.BOTH, expand=True)
        tk.Button(out_frame, text="清除", command=lambda: self.tool_out.delete(1.0, tk.END),
                  bg=th["button_bg"], fg=th["button_fg"],
                  activebackground=th["button_active_bg"], activeforeground=th["button_fg"]).pack(pady=3)

        self._add_copyright_place(t)

    # -------------------- 辅助函数 --------------------
    def _add_copyright_place(self, parent):
        t = self._theme
        lbl1 = tk.Label(parent, text="© Boonray伯镭科技有限公司", font=("Arial", 8, "normal"), fg=t["hint_fg"], bg=t["bg"])
        lbl1.place(relx=1.0, rely=1.0, anchor="se", x=-10, y=-22)  # 右下角，右侧偏移-10，向上偏移22

    def _safe_append(self, widget, text):
        widget.after(0, lambda: (widget.insert(tk.END, text), widget.see(tk.END)))

    def on_closing(self):
        self._monitor_running = False
        if self._monitor_after_id:
            self.after_cancel(self._monitor_after_id)
            self._monitor_after_id = None
        self._stop_auto_refresh()
        # 取消所有 after 回调
        for after_id in self.tk.call('after', 'info'):
            try:
                self.after_cancel(after_id)
            except:
                pass
        self.task_mgr.shutdown()
        self.master.destroy()

    def _on_tab_change(self, event):
        current = self.notebook.select()
        for name, frame in self.tabs.items():
            if str(frame) == current:
                if name == "监控面板":
                    if not self._monitor_running:
                        self._monitor_running = True
                        self._refresh_monitor()
                elif name == "容器管理":
                    # 首次进入立即刷新一次
                    if not self._container_tab_loaded:
                        self.refresh_container_list()
                        self._container_tab_loaded = True
                    # 如果自动刷新开启，启动循环
                    if self.auto_refresh_var.get():
                        self._start_auto_refresh()
                else:
                    self._monitor_running = False
                    if self._monitor_after_id:
                        self.after_cancel(self._monitor_after_id)
                        self._monitor_after_id = None
                    self._stop_auto_refresh()
                break

    def get_selected_container(self):
        sel = self.container_tree.selection()
        if not sel:
            messagebox.showwarning("提示","请选择容器")
            return None
        if len(sel)>1:
            messagebox.showwarning("提示","仅支持单个容器")
            return None
        name = self.container_tree.item(sel[0])['values'][0]
        status = DockerManager.get_container_info(name, "{{.State.Status}}")
        if status != "running":
            messagebox.showerror("错误", f"{name} 未运行")
            return None
        return name

    # -------------------- 业务方法 --------------------
    def browse_script_dir(self):
        d = filedialog.askdirectory(initialdir=self.cfg["scripts_dir"].get())
        if d:
            self.cfg["scripts_dir"].set(d)
            self.refresh_script_list()

    def _browse_dir(self, key):
        d = filedialog.askdirectory(initialdir=self.cfg[key].get())
        if d:
            self.cfg[key].set(d)

    def generate_scripts_ros2(self):
        cfg = {k:v.get() for k,v in self.cfg.items()}
        required = [cfg["launch_dir"], cfg["scripts_dir"], cfg["logs_dir"], cfg["host_install"]]
        for d in required:
            if not os.path.isdir(d) and not messagebox.askyesno("警告", f"{d} 不存在，继续?"):
                return
        def do_gen():
            gen = ROS2ScriptGenerator(cfg)
            cars = gen.generate()
            return cars
        def on_success(cars):
            self.gen_status.set(f"✅ 生成 {len(cars)} 个ROS2脚本")
            messagebox.showinfo("完成", f"ROS2脚本已生成至 {cfg['scripts_dir']}\n车辆标识: {', '.join(cars)}")
            self.refresh_script_list()
        def on_error(e):
            self.gen_status.set("❌ 失败")
            messagebox.showerror("错误", str(e))
        self.task_mgr.submit(do_gen, on_success, on_error)

    def refresh_script_list(self):
        self.script_list.delete(0, tk.END)
        d = self.cfg["scripts_dir"].get()
        if os.path.isdir(d):
            for f in sorted([f for f in os.listdir(d) if f.startswith("start_docker_ros2_") and f.endswith(".sh")]):
                self.script_list.insert(tk.END, f)

    def _select_all_scripts(self):
        self.script_list.select_set(0, tk.END)

    def _clear_script_selection(self):
        self.script_list.selection_clear(0, tk.END)

    def _invert_script_selection(self):
        size = self.script_list.size()
        for i in range(size):
            if i in self.script_list.curselection():
                self.script_list.selection_clear(i)
            else:
                self.script_list.selection_set(i)

    def _run_single_script(self, script_path, script_name, output_widget, result_dict, index):
        self._safe_append(output_widget, f"\n▶ [{script_name}] 开始执行\n")
        try:
            proc = subprocess.Popen(
                ["bash", script_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1
            )
            for line in iter(proc.stdout.readline, ''):
                if line:
                    self._safe_append(output_widget, f"[{script_name}] {line}")
            proc.wait()
            if proc.returncode == 0:
                self._safe_append(output_widget, f"✅ [{script_name}] 执行成功 (返回码 {proc.returncode})\n")
                result_dict[index] = True
            else:
                self._safe_append(output_widget, f"❌ [{script_name}] 执行失败 (返回码 {proc.returncode})\n")
                result_dict[index] = False
        except Exception as e:
            self._safe_append(output_widget, f"❌ [{script_name}] 异常: {e}\n")
            result_dict[index] = False

    def execute_scripts(self):
        selected = self.script_list.curselection()
        if not selected:
            messagebox.showwarning("警告", "至少选一个脚本")
            return

        scripts_dir = self.cfg["scripts_dir"].get()
        scripts = []
        for idx in selected:
            script_file = self.script_list.get(idx)
            full_path = os.path.join(scripts_dir, script_file)
            if os.path.isfile(full_path):
                scripts.append((full_path, script_file))
            else:
                messagebox.showerror("错误", f"脚本文件不存在: {full_path}")
                return

        mode = self.exec_mode.get()
        self.script_out.delete(1.0, tk.END)
        self._safe_append(self.script_out, f"※ 执行模式: {mode}，共 {len(scripts)} 个脚本\n")

        def finish_refresh():
            # 脚本执行完成后延迟刷新容器列表（等待容器完全启动）
            self.after(1500, self.refresh_container_list)

        if mode == "顺序":
            def sequential_run():
                success_count = 0
                for path, name in scripts:
                    proc = subprocess.Popen(
                        ["bash", path],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        bufsize=1
                    )
                    self._safe_append(self.script_out, f"\n▶ [{name}] 开始执行\n")
                    for line in iter(proc.stdout.readline, ''):
                        if line:
                            self._safe_append(self.script_out, f"[{name}] {line}")
                    proc.wait()
                    if proc.returncode == 0:
                        self._safe_append(self.script_out, f"✅ [{name}] 执行成功\n")
                        success_count += 1
                    else:
                        self._safe_append(self.script_out, f"❌ [{name}] 执行失败 (返回码 {proc.returncode})\n")
                self._safe_append(self.script_out, f"\n★ 顺序执行完成: 成功 {success_count} / 总计 {len(scripts)}\n")
                finish_refresh()
            threading.Thread(target=sequential_run, daemon=True).start()
        else:
            def parallel_run():
                results = {}
                with ThreadPoolExecutor(max_workers=len(scripts)) as executor:
                    futures = {}
                    for idx, (path, name) in enumerate(scripts):
                        future = executor.submit(self._run_single_script, path, name, self.script_out, results, idx)
                        futures[future] = (idx, name)
                    for future in as_completed(futures):
                        idx, name = futures[future]
                        try:
                            future.result()
                        except Exception as e:
                            self._safe_append(self.script_out, f"❌ [{name}] 线程异常: {e}\n")
                            results[idx] = False
                success = sum(1 for v in results.values() if v)
                total = len(results)
                self._safe_append(self.script_out, f"\n★ 并行执行完成: 成功 {success} / 总计 {total}\n")
                finish_refresh()
            threading.Thread(target=parallel_run, daemon=True).start()

    def kill_all_rviz(self):
        self._safe_append(self.script_out, "↻ 关闭所有rviz...\n")
        subprocess.run(["pkill","-f","rviz"])
        self._safe_append(self.script_out, "✅ 完成\n")

    def refresh_container_list(self):
        # 防抖：若短时间内多次调用，只执行最后一次
        if hasattr(self, '_refresh_timer') and self._refresh_timer:
            self.after_cancel(self._refresh_timer)
        self._refresh_timer = self.after(300, self._do_refresh_container_list)

    def _do_refresh_container_list(self):
        self._refresh_timer = None
        def do_refresh():
            return DockerManager.list_containers(running_only=True, filter_name="ros2_")
        def on_success(containers):
            for i in self.container_tree.get_children():
                self.container_tree.delete(i)
            run = len(containers)
            self.container_stat.config(text=f"容器统计: 运行 {run} / 总计 {run}")
            for c in containers:
                self.container_tree.insert("", tk.END, values=(c["name"], c["status"], c["image"], c["created"]))
        self.task_mgr.submit(do_refresh, on_success)

    def stop_selected(self):
        selected = self.container_tree.selection()
        if not selected:
            self._safe_append(self.container_out, "⚠️ 未选中任何容器\n")
            return
        names = [self.container_tree.item(i)['values'][0] for i in selected]
        def do_stop():
            results = []
            for name in names:
                rc, _, err = DockerManager.stop_container(name)
                results.append((name, rc==0, err))
            return results
        def on_success(results):
            for name, ok, err in results:
                if ok:
                    self._safe_append(self.container_out, f"✅ {name} 已停止\n")
                else:
                    self._safe_append(self.container_out, f"❌ 停止 {name} 失败: {err}\n")
            self._safe_append(self.container_out, "★ 所有选中容器已处理完毕\n")
            self.refresh_container_list()
        self.task_mgr.submit(do_stop, on_success)

    def stop_all_ros2_containers(self):
        if not messagebox.askyesno("确认","停止所有 ROS2 容器 (名称以 ros2_ 开头)?"):
            return
        self._safe_append(self.container_out, "⏹️ 正在停止所有 ROS2 容器...\n")
        def do_stop_all():
            return DockerManager.stop_all_ros2_containers()
        def on_success(results):
            for name, ok, err in results:
                if ok:
                    self._safe_append(self.container_out, f"✅ {name} 已停止\n")
                else:
                    self._safe_append(self.container_out, f"❌ {name} 停止失败: {err}\n")
            self._safe_append(self.container_out, "★ 所有 ROS2 容器已停止\n")
            self.refresh_container_list()
        self.task_mgr.submit(do_stop_all, on_success)

    def enter_container(self, mode):
        name = self.get_selected_container()
        if not name:
            return
        base = name[5:]
        launch_dir = self.cfg["launch_dir"].get()
        py_files = [f for f in os.listdir(launch_dir) if f.endswith('.py')]
        if base.isdigit():
            py_candidate = f"simulation_launch{base}.py"
            launch_file = py_candidate if py_candidate in py_files else "simulation_launch.py"
        else:
            launch_file = f"{base}.py" if f"{base}.py" in py_files else "simulation_launch.py"
        full_cmd = f"docker exec -it {name} bash -c \"echo; echo '※ 请手动执行以下命令启动仿真:'; echo '    source install/setup.bash'; echo '    ros2 launch simulation_launches {launch_file}'; echo; exec bash\""
        if mode == "root":
            full_cmd = full_cmd.replace("docker exec -it", "docker exec --user root -it")
        script = tempfile.mktemp('.sh')
        with open(script,'w') as f:
            f.write(f"#!/bin/bash\n{full_cmd}\necho '会话结束，按回车关闭...'\nread\n")
        os.chmod(script, 0o700)
        term = next((t for t in ["terminator","gnome-terminal","xfce4-terminal","mate-terminal","konsole","xterm"] if shutil.which(t)), None)
        if term:
            subprocess.Popen([term, "-e", f"bash {script}"])
            threading.Timer(2, lambda: os.unlink(script) if os.path.exists(script) else None).start()
        else:
            self._safe_append(self.container_out, f"无终端，请手动运行：{full_cmd}\n")

    def open_rviz2(self):
        name = self.get_selected_container()
        if not name:
            return
        def do_rviz():
            env = DockerManager.get_container_info(name, "{{.Config.Env}}")
            domain_id = "0"
            if env:
                match = re.search(r'ROS_DOMAIN_ID=(\d+)', env)
                if match:
                    domain_id = match.group(1)
            rviz_config = None
            candidate_paths = [
                "/home/boonray/install/simulation_launches/share/simulation_launches/config/simu.rviz",
                "/home/boonray/install/simulation/launches/share/simulation_launches/config/simu.rviz",
                "/home/boonray/install/simulation_launches/share/simulation_launches/config/simulation.rviz",
            ]
            for cand in candidate_paths:
                rc, out, _ = DockerManager.exec_command(name, f"test -f {cand} && echo exists")
                if out.strip() == "exists":
                    rviz_config = cand
                    break
            if rviz_config is None:
                host_config = os.path.expanduser("~/robotruck_ros2/install/simulation_launches/share/simulation_launches/config/simu.rviz")
                if os.path.exists(host_config):
                    subprocess.run(["docker", "cp", host_config, f"{name}:/tmp/rviz_config.rviz"])
                    rviz_config = "/tmp/rviz_config.rviz"
            if rviz_config:
                rviz_cmd = f"cd /home/boonray && source install/setup.bash && export ROS_DOMAIN_ID={domain_id} && rviz2 -d {rviz_config}"
            else:
                rviz_cmd = f"cd /home/boonray && source install/setup.bash && export ROS_DOMAIN_ID={domain_id} && rviz2"
            DockerManager.exec_command(name, rviz_cmd, detach=True)
            return f"已启动 RViz2 (domain_id={domain_id})"
        def on_success(msg):
            self._safe_append(self.container_out, f"✅ {msg}\n")
        self.task_mgr.submit(do_rviz, on_success)

    # ========== 增强的节点管理 ==========
    def ros_nodes(self):
        name = self.get_selected_container()
        if not name:
            return
        win = tk.Toplevel(self)
        win.title(f"节点管理 - {name}")
        win.geometry("600x500")

        frame_top = ttk.Frame(win)
        frame_top.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        listbox = tk.Listbox(frame_top, selectmode=tk.SINGLE, height=15)
        listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar = ttk.Scrollbar(frame_top, orient=tk.VERTICAL, command=listbox.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        listbox.config(yscrollcommand=scrollbar.set)

        frame_bottom = ttk.Frame(win)
        frame_bottom.pack(fill=tk.X, padx=10, pady=5)

        kill_cmd_label = tk.Label(frame_bottom, text="选中节点后显示 kill 命令", anchor='w',
                                  fg=self._theme["accent"], bg=self._theme["bg"])
        kill_cmd_label.pack(fill=tk.X, pady=2)

        def refresh():
            listbox.delete(0, tk.END)
            cmd = f"source {self.cfg['container_install'].get()}/setup.bash && ros2 node list"
            rc, out, _ = DockerManager.exec_command(name, cmd)
            for n in out.split():
                if n and n not in ("/rosout", "/parameter_events"):
                    listbox.insert(tk.END, n)

        def on_select(event):
            sel = listbox.curselection()
            if sel:
                node = listbox.get(sel[0])
                kill_cmd_label.config(text=f"Kill 命令: ros2 node kill {node}")
            else:
                kill_cmd_label.config(text="选中节点后显示 kill 命令")

        def kill_node():
            sel = listbox.curselection()
            if not sel:
                messagebox.showwarning("提示", "请先选择一个节点")
                return
            node = listbox.get(sel[0])
            if messagebox.askyesno("确认", f"确定要 kill 节点 {node} 吗？"):
                kill_cmd = f"source {self.cfg['container_install'].get()}/setup.bash && ros2 node kill {node}"
                DockerManager.exec_command(name, kill_cmd)
                refresh()

        def open_terminal_with_nodes():
            cmd = f"source {self.cfg['container_install'].get()}/setup.bash && echo '--- ROS2 节点列表 ---' && ros2 node list && exec bash"
            self._open_terminal_and_run_cmd(name, cmd, title=f"节点列表 - {name}")

        btn_frame = ttk.Frame(frame_bottom)
        btn_frame.pack(fill=tk.X, pady=5)
        ttk.Button(btn_frame, text="刷新", command=refresh).pack(side=tk.LEFT, padx=3)
        ttk.Button(btn_frame, text="断开选中节点", command=kill_node).pack(side=tk.LEFT, padx=3)
        ttk.Button(btn_frame, text="打开终端 (显示节点)", command=open_terminal_with_nodes).pack(side=tk.LEFT, padx=3)
        ttk.Button(btn_frame, text="关闭", command=win.destroy).pack(side=tk.RIGHT, padx=3)

        listbox.bind("<<ListboxSelect>>", on_select)
        refresh()

    # ========== 新增话题管理 ==========
    def topic_management(self):
        name = self.get_selected_container()
        if not name:
            return
        win = tk.Toplevel(self)
        win.title(f"话题管理 - {name}")
        win.geometry("700x550")

        frame_top = ttk.Frame(win)
        frame_top.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        listbox = tk.Listbox(frame_top, selectmode=tk.SINGLE, height=18)
        listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar = ttk.Scrollbar(frame_top, orient=tk.VERTICAL, command=listbox.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        listbox.config(yscrollcommand=scrollbar.set)

        frame_bottom = ttk.Frame(win)
        frame_bottom.pack(fill=tk.X, padx=10, pady=5)

        topic_info_label = tk.Label(frame_bottom, text="选中话题后显示详细信息", anchor='w',
                                    fg=self._theme["accent"], bg=self._theme["bg"], wraplength=650)
        topic_info_label.pack(fill=tk.X, pady=2)

        def refresh_topics():
            listbox.delete(0, tk.END)
            cmd = f"source {self.cfg['container_install'].get()}/setup.bash && ros2 topic list"
            rc, out, _ = DockerManager.exec_command(name, cmd)
            for t in out.split():
                listbox.insert(tk.END, t)

        def on_select_topic(event):
            sel = listbox.curselection()
            if not sel:
                return
            topic = listbox.get(sel[0])
            type_cmd = f"source {self.cfg['container_install'].get()}/setup.bash && ros2 topic info {topic} | grep 'Type:' | awk '{{print $2}}'"
            rc, typ, _ = DockerManager.exec_command(name, type_cmd)
            topic_type = typ.strip() if typ else "未知"
            stop_cmd_example = f"ros2 topic pub --once {topic} {topic_type} 'data: stop'"
            if topic_type == "未知":
                stop_cmd_example = f"ros2 topic pub --once {topic} std_msgs/String 'data: stop'"
            info_text = f"话题: {topic}\n类型: {topic_type}\n终止示例: {stop_cmd_example}\n提示: 可打开终端使用 ros2 topic echo 监控，或 kill 发布节点。"
            topic_info_label.config(text=info_text)

        def open_terminal_echo():
            sel = listbox.curselection()
            if not sel:
                messagebox.showwarning("提示", "请先选择一个话题")
                return
            topic = listbox.get(sel[0])
            cmd = f"source {self.cfg['container_install'].get()}/setup.bash && echo '--- echo 话题 {topic} ---' && ros2 topic echo {topic}"
            self._open_terminal_and_run_cmd(name, cmd, title=f"echo话题 {topic} - {name}")

        def open_terminal_pub_stop():
            sel = listbox.curselection()
            if not sel:
                messagebox.showwarning("提示", "请先选择一个话题")
                return
            topic = listbox.get(sel[0])
            type_cmd = f"source {self.cfg['container_install'].get()}/setup.bash && ros2 topic info {topic} | grep 'Type:' | awk '{{print $2}}'"
            rc, typ, _ = DockerManager.exec_command(name, type_cmd)
            topic_type = typ.strip() if typ else "std_msgs/String"
            stop_cmd = f"ros2 topic pub --once {topic} {topic_type} 'data: stop'"
            cmd = f"source {self.cfg['container_install'].get()}/setup.bash && echo '执行命令: {stop_cmd}' && {stop_cmd} && echo '已发送停止消息，等待回车退出...' && read"
            self._open_terminal_and_run_cmd(name, cmd, title=f"停止话题 {topic} - {name}")

        btn_frame = ttk.Frame(frame_bottom)
        btn_frame.pack(fill=tk.X, pady=5)
        ttk.Button(btn_frame, text="刷新话题列表", command=refresh_topics).pack(side=tk.LEFT, padx=3)
        ttk.Button(btn_frame, text="终端中 echo 话题", command=open_terminal_echo).pack(side=tk.LEFT, padx=3)
        ttk.Button(btn_frame, text="发送停止消息 (示例)", command=open_terminal_pub_stop).pack(side=tk.LEFT, padx=3)
        ttk.Button(btn_frame, text="关闭", command=win.destroy).pack(side=tk.RIGHT, padx=3)

        listbox.bind("<<ListboxSelect>>", on_select_topic)
        refresh_topics()

    def _open_terminal_and_run_cmd(self, container_name, cmd, title="ROS2 Command"):
        script = tempfile.mktemp('.sh')
        with open(script, 'w') as f:
            f.write(f"#!/bin/bash\n")
            f.write(f"docker exec -it {container_name} bash << 'DOCKEREOF'\n")
            f.write(f"{cmd}; exec bash\n")
            f.write(f"DOCKEREOF\n")
            f.write(f"echo ''\n")
            f.write(f"echo '会话结束，按回车关闭...'\n")
            f.write(f"read\n")
        os.chmod(script, 0o700)

        terminals = [
            ("gnome-terminal", ["--", "bash", script]),
            ("terminator", ["-e", f"bash {script}"]),
            ("xfce4-terminal", ["-e", f"bash {script}"]),
            ("mate-terminal", ["-e", f"bash {script}"]),
            ("konsole", ["-e", f"bash {script}"]),
            ("xterm", ["-e", f"bash {script}"]),
        ]
        for term, args in terminals:
            if shutil.which(term):
                try:
                    subprocess.Popen([term] + args)
                    threading.Timer(5, lambda: os.unlink(script) if os.path.exists(script) else None).start()
                    return True
                except Exception:
                    continue
        os.unlink(script)
        self._safe_append(self.container_out, f"⚠️ 未找到图形终端，请在容器内手动执行：\ndocker exec -it {container_name} bash -c '{cmd}; exec bash'\n")
        return False

    def copy_bag(self):
        name = self.get_selected_container()
        if not name:
            return
        num_match = re.search(r'ros2_(.+)', name)
        if not num_match:
            self._safe_append(self.container_out, "无法提取车辆标识\n")
            return
        ident = num_match.group(1)
        bag_storage = self.cfg["bag_storage"].get()
        container_bag_path = self.cfg["container_bag_path"].get()
        target = os.path.join(bag_storage, ident)
        os.makedirs(target, exist_ok=True)
        self._safe_append(self.container_out, f"▣ 正在从 {name} 拷贝 bag 文件到 {target} ...\n")
        rc, out, _ = DockerManager.exec_command(name, f"ls {container_bag_path}/*.bag 2>/dev/null")
        files = [os.path.basename(f) for f in out.split() if f.endswith('.bag')]
        if not files:
            messagebox.showinfo("提示", "无bag文件")
            return
        win = tk.Toplevel(self)
        win.title(f"拷贝Bag - {name}")
        win.geometry("500x400")
        listbox = tk.Listbox(win, selectmode=tk.MULTIPLE)
        listbox.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        for f in files:
            listbox.insert(tk.END, f)
        def do_copy():
            for idx in listbox.curselection():
                bag = files[idx]
                subprocess.run(["docker", "cp", f"{name}:{container_bag_path}/{bag}", os.path.join(target, bag)], check=True)
                self._safe_append(self.container_out, f"✅ {bag} -> {target}\n")
            win.destroy()
        ttk.Button(win, text="拷贝选中", command=do_copy).pack(pady=5)

    def set_resource_limits_optimized(self):
        result = subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True)
        containers = [c for c in result.stdout.split() if c.startswith("ros2_")]
        if not containers:
            messagebox.showwarning("提示", "没有运行中的ROS2容器")
            return

        win = tk.Toplevel(self)
        win.title("资源限制设置 - 动态调整")
        win.geometry("750x550")

        info_text = "※ 提示：CPU和内存限制可以动态修改，立即生效。\n   GPU限制需要重启容器才能生效，建议在启动脚本中预设。"
        ttk.Label(win, text=info_text, foreground="blue", font=('Arial', 9)).pack(pady=5)

        preset_frame = ttk.LabelFrame(win, text="快速选择预设值")
        preset_frame.pack(fill=tk.X, padx=10, pady=5)

        selected_container = tk.StringVar()
        PRESET_LIMITS = [
            {"name": "标准", "cpus": 2.0, "memory_gb": 4},
            {"name": "高性能", "cpus": 4.0, "memory_gb": 8},
            {"name": "极限", "cpus": 8.0, "memory_gb": 16},
        ]
        for preset in PRESET_LIMITS:
            ttk.Button(preset_frame, text=f"{preset['name']} (CPU {preset['cpus']}核 / 内存 {preset['memory_gb']}GB)",
                      command=lambda p=preset: self._apply_preset_to_container(p, selected_container, win)).pack(side=tk.LEFT, padx=5, pady=5)

        frame = ttk.Frame(win)
        frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        tree = ttk.Treeview(frame, columns=("name", "type", "current_cpu", "current_mem", "new_cpu", "new_mem"), show="headings", height=6)
        tree.heading("name", text="容器名")
        tree.heading("type", text="类型")
        tree.heading("current_cpu", text="当前CPU(核)")
        tree.heading("current_mem", text="当前内存(GB)")
        tree.heading("new_cpu", text="新CPU(核)")
        tree.heading("new_mem", text="新内存(GB)")
        tree.column("name", width=150)
        tree.column("type", width=60)
        tree.column("current_cpu", width=100)
        tree.column("current_mem", width=100)
        tree.column("new_cpu", width=100)
        tree.column("new_mem", width=100)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        scrollbar = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=tree.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        tree.configure(yscrollcommand=scrollbar.set)

        entries = {}
        for name in containers:
            container_type = "ROS2"
            inspect_cpu = subprocess.run(["docker", "inspect", "--format='{{.HostConfig.NanoCpus}}'", name],
                                        capture_output=True, text=True).stdout.strip().strip("'")
            current_cpu = float(int(inspect_cpu) / 1e9) if inspect_cpu and inspect_cpu.isdigit() else 2.0
            inspect_mem = subprocess.run(["docker", "inspect", "--format='{{.HostConfig.Memory}}'", name],
                                        capture_output=True, text=True).stdout.strip().strip("'")
            current_mem = float(int(inspect_mem) / (1024**3)) if inspect_mem and inspect_mem.isdigit() else 4.0
            values = (name, container_type, f"{current_cpu:.1f}", f"{current_mem:.1f}", "", "")
            item = tree.insert("", tk.END, values=values)
            entries[name] = {"item": item, "current_cpu": current_cpu, "current_mem": current_mem, "type": container_type}

        def on_select(event):
            selection = tree.selection()
            if selection:
                item = selection[0]
                name = tree.item(item, "values")[0]
                selected_container.set(name)
        tree.bind("<<TreeviewSelect>>", on_select)

        def edit_cell(event):
            region = tree.identify_region(event.x, event.y)
            if region != "cell":
                return
            column = tree.identify_column(event.x)
            item = tree.identify_row(event.y)
            if not item:
                return
            col_idx = int(column.replace("#", "")) - 1
            if col_idx not in [4, 5]:
                return
            values = list(tree.item(item, "values"))
            entry_edit = ttk.Entry(tree)
            entry_edit.place(x=event.x, y=event.y, width=80)
            entry_edit.insert(0, values[col_idx])
            entry_edit.focus()
            def save_edit():
                new_val = entry_edit.get()
                values[col_idx] = new_val
                tree.item(item, values=values)
                entry_edit.destroy()
            entry_edit.bind("<Return>", lambda e: save_edit())
            entry_edit.bind("<FocusOut>", lambda e: save_edit())
        tree.bind("<Double-1>", edit_cell)

        def apply_all():
            modified_count = 0
            for name, data in entries.items():
                item = data["item"]
                values = tree.item(item, "values")
                if len(values) >= 6:
                    new_cpu_str = values[4].strip()
                    new_mem_str = values[5].strip()
                    if new_cpu_str:
                        try:
                            new_cpu = float(new_cpu_str)
                            if new_cpu != data["current_cpu"]:
                                subprocess.run(["docker", "update", "--cpus", str(new_cpu), name], capture_output=True)
                                self.container_out.insert(tk.END, f"✅ 容器 {name}: CPU {data['current_cpu']} -> {new_cpu}核\n")
                                modified_count += 1
                        except:
                            pass
                    if new_mem_str:
                        try:
                            new_mem = float(new_mem_str)
                            if new_mem != data["current_mem"]:
                                subprocess.run(["docker", "update", "--memory", f"{new_mem}g", name], capture_output=True)
                                self.container_out.insert(tk.END, f"✅ 容器 {name}: 内存 {data['current_mem']} -> {new_mem}GB\n")
                                modified_count += 1
                        except:
                            pass
            if modified_count > 0:
                self.container_out.see(tk.END)
                messagebox.showinfo("完成", f"已更新 {modified_count} 个容器的资源限制")
            else:
                messagebox.showinfo("提示", "没有检测到有效的修改")
            win.destroy()

        def apply_selected():
            name = selected_container.get()
            if not name:
                messagebox.showwarning("提示", "请先选择容器")
                return
            item = entries[name]["item"]
            values = tree.item(item, "values")
            if len(values) >= 6:
                new_cpu_str = values[4].strip()
                new_mem_str = values[5].strip()
                if not new_cpu_str and not new_mem_str:
                    messagebox.showwarning("提示", "请填写新CPU或内存值")
                    return
                if new_cpu_str:
                    try:
                        new_cpu = float(new_cpu_str)
                        subprocess.run(["docker", "update", "--cpus", str(new_cpu), name], capture_output=True)
                        self.container_out.insert(tk.END, f"✅ 容器 {name}: CPU 已更新为 {new_cpu}核\n")
                    except:
                        self.container_out.insert(tk.END, f"❌ 容器 {name}: CPU 值无效\n")
                if new_mem_str:
                    try:
                        new_mem = float(new_mem_str)
                        subprocess.run(["docker", "update", "--memory", f"{new_mem}g", name], capture_output=True)
                        self.container_out.insert(tk.END, f"✅ 容器 {name}: 内存已更新为 {new_mem}GB\n")
                    except:
                        self.container_out.insert(tk.END, f"❌ 容器 {name}: 内存值无效\n")
                self.container_out.see(tk.END)
                messagebox.showinfo("完成", f"已更新容器 {name} 的资源限制")
                win.destroy()

        btn_frame = ttk.Frame(win)
        btn_frame.pack(fill=tk.X, pady=10)
        ttk.Button(btn_frame, text="应用到选中容器", command=apply_selected).pack(side=tk.LEFT, padx=10)
        ttk.Button(btn_frame, text="应用到所有容器", command=apply_all).pack(side=tk.LEFT, padx=10)
        ttk.Button(btn_frame, text="关闭", command=win.destroy).pack(side=tk.RIGHT, padx=10)

        gpu_frame = ttk.LabelFrame(win, text="GPU限制说明")
        gpu_frame.pack(fill=tk.X, padx=10, pady=5)
        ttk.Label(gpu_frame, text="⚠️ GPU 限制无法动态修改，需要重启容器才能生效。", foreground="orange").pack(pady=5)
        ttk.Label(gpu_frame, text="   如需调整 GPU 资源，请在生成脚本时修改 --gpus 参数，或使用'移除GPU参数'功能。").pack(pady=2)

    def _apply_preset_to_container(self, preset, selected_container, parent_win):
        name = selected_container.get()
        if not name:
            messagebox.showwarning("提示", "请先在表格中选择一个容器")
            return
        for child in parent_win.winfo_children():
            if isinstance(child, ttk.Frame):
                for sub in child.winfo_children():
                    if isinstance(sub, ttk.Treeview):
                        tree = sub
                        for item in tree.get_children():
                            values = tree.item(item, "values")
                            if values and values[0] == name:
                                new_values = list(values)
                                new_values[4] = str(preset["cpus"])
                                new_values[5] = str(preset["memory_gb"])
                                tree.item(item, values=tuple(new_values))
                                messagebox.showinfo("提示", f"已为容器 {name} 预设 CPU {preset['cpus']}核, 内存 {preset['memory_gb']}GB\n请点击'应用到选中容器'生效")
                                return

    def sim_feedback_enhanced(self):
        name = self.get_selected_container()
        if not name:
            return
        is_ros2 = True
        win = tk.Toplevel(self)
        win.title(f"模拟反馈 - {name}")
        win.geometry("700x600")

        method_frame = ttk.LabelFrame(win, text="注入方式", padding=5)
        method_frame.pack(fill=tk.X, padx=10, pady=5)
        method_var = tk.StringVar(value="topic")
        ttk.Radiobutton(method_frame, text="话题发布 (change_status)", variable=method_var, value="topic").pack(anchor=tk.W, padx=10)
        ttk.Radiobutton(method_frame, text="参数设置 (ros2 param set)", variable=method_var, value="param").pack(anchor=tk.W, padx=10)

        content_frame = ttk.Frame(win)
        content_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        topic_frame = ttk.Frame(content_frame)
        param_frame = ttk.Frame(content_frame)

        topic_notebook = ttk.Notebook(topic_frame)
        topic_notebook.pack(fill=tk.BOTH, expand=True)
        tab_preset = ttk.Frame(topic_notebook)
        tab_continuous = ttk.Frame(topic_notebook)
        tab_custom = ttk.Frame(topic_notebook)
        topic_notebook.add(tab_preset, text="预设故障")
        topic_notebook.add(tab_continuous, text="连续值（油量等）")
        topic_notebook.add(tab_custom, text="自定义")

        preset_items = [item for item, info in SIM_FEEDBACK_OPTS.items() if "values" in info and "value_type" not in info]
        left_col = ttk.Frame(tab_preset)
        left_col.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=5)
        right_col = ttk.Frame(tab_preset)
        right_col.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True, padx=5)
        for i, item in enumerate(preset_items):
            target = left_col if i % 2 == 0 else right_col
            btn = ttk.Button(target, text=item, command=lambda o=item: self._topic_feedback_subwin(name, is_ros2, o, SIM_FEEDBACK_OPTS[o]))
            btn.pack(pady=4, padx=5, anchor='w')

        continuous_frame = ttk.Frame(tab_continuous)
        continuous_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        ttk.Label(continuous_frame, text="剩余油量 (0.0 ~ 100.0):", font=('Arial', 10, 'bold')).pack(anchor=tk.W, pady=5)
        fuel_var = tk.DoubleVar(value=50.0)
        fuel_scale = ttk.Scale(continuous_frame, from_=0.0, to=100.0, variable=fuel_var, orient=tk.HORIZONTAL, length=300)
        fuel_scale.pack(fill=tk.X, pady=5)
        fuel_entry = ttk.Entry(continuous_frame, textvariable=fuel_var, width=10)
        fuel_entry.pack(pady=5)
        def send_fuel():
            value = fuel_var.get()
            if value < 0.0 or value > 100.0:
                messagebox.showwarning("范围错误", "油量必须在 0.0 ~ 100.0 之间")
                return
            key = SIM_FEEDBACK_OPTS["剩余油量"]["aliases"][0]
            data = f"{key}:{value:.1f}"
            self._publish_change_status(name, is_ros2, data, f"设置油量={value:.1f}")
        ttk.Button(continuous_frame, text="下发油量", command=send_fuel).pack(pady=10)

        ttk.Label(tab_custom, text="自定义话题发布 (key:value; 可多个，分号隔开)").pack(pady=5)
        custom_entry = ttk.Entry(tab_custom, width=50)
        custom_entry.pack(pady=5)
        def send_custom():
            data = custom_entry.get().strip()
            if not data:
                messagebox.showwarning("提示", "请输入自定义数据")
                return
            self._publish_change_status(name, is_ros2, data, "发布自定义话题")
        ttk.Button(tab_custom, text="发送自定义", command=send_custom).pack(pady=5)

        preset_frame = ttk.LabelFrame(param_frame, text="预设参数")
        preset_frame.pack(fill=tk.X, pady=5)
        for param_name, info in PARAM_SETTINGS.items():
            btn = ttk.Button(preset_frame, text=param_name,
                             command=lambda p=info['param'], vals=info['values']: self._param_feedback_subwin(name, is_ros2, p, vals))
            btn.pack(side=tk.LEFT, padx=5, pady=5)

        custom_frame = ttk.LabelFrame(param_frame, text="自定义参数")
        custom_frame.pack(fill=tk.X, pady=5)
        ttk.Label(custom_frame, text="参数名:").grid(row=0, column=0, padx=5)
        param_entry = ttk.Entry(custom_frame, width=20)
        param_entry.grid(row=0, column=1, padx=5)
        ttk.Label(custom_frame, text="值:").grid(row=0, column=2, padx=5)
        value_entry = ttk.Entry(custom_frame, width=20)
        value_entry.grid(row=0, column=3, padx=5)
        def send_custom_param():
            p = param_entry.get().strip()
            v = value_entry.get().strip()
            if not p or not v:
                messagebox.showwarning("提示", "请填写参数名和值")
                return
            self._set_ros_param(name, is_ros2, p, v)
        ttk.Button(custom_frame, text="设置", command=send_custom_param).grid(row=0, column=4, padx=5)

        def switch_method():
            method = method_var.get()
            if method == "topic":
                param_frame.pack_forget()
                topic_frame.pack(fill=tk.BOTH, expand=True)
            else:
                topic_frame.pack_forget()
                param_frame.pack(fill=tk.BOTH, expand=True)
        switch_method()
        method_var.trace_add('write', lambda *_: switch_method())

    def _publish_change_status(self, container_name, is_ros2, data_str, description):
        cmd = f'source /home/boonray/install/setup.bash && ros2 topic pub --once /mock_truck/change_status std_msgs/String "data: \'{data_str}\'"'
        self._open_terminal_and_run_cmd(container_name, cmd, title=description)

    def _topic_feedback_subwin(self, container_name, is_ros2, opt, info):
        sub = tk.Toplevel(self)
        sub.title(opt)
        sub.geometry("300x250")
        ttk.Label(sub, text=f"选择 {opt} 的值", font=('Arial',10,'bold')).pack(pady=10)
        for val in info["values"]:
            def send(val=val):
                key = info["key"]
                if "aliases" in info and info["aliases"]:
                    key = info["aliases"][0]
                num = info["map"][val]
                if "range" in info:
                    try:
                        ival = int(num)
                        if not (info["range"][0] <= ival <= info["range"][1]):
                            messagebox.showwarning("范围错误", f"{opt} 的值 {val} 对应数值 {num} 超出范围 {info['range']}")
                            return
                    except:
                        pass
                data = f"{key}:{num}"
                self._publish_change_status(container_name, is_ros2, data, f"发布 {opt}={val}")
                sub.destroy()
            ttk.Button(sub, text=val, command=send, width=20).pack(pady=5)

    def _set_ros_param(self, container_name, is_ros2, param_name, value):
        cmd = f"source /home/boonray/install/setup.bash && ros2 param set /mock_truck {param_name} {value}"
        full_cmd = f"docker exec {container_name} bash -c \"{cmd}\""
        def do_set():
            rc, out, err = subprocess.run(full_cmd, shell=True, capture_output=True, text=True)
            return rc == 0, out, err
        def on_success(result):
            ok, out, err = result
            if ok:
                self._safe_append(self.container_out, f"✅ 设置参数 {param_name}={value} 成功\n")
                if out:
                    self._safe_append(self.container_out, f"   输出: {out}\n")
            else:
                self._safe_append(self.container_out, f"❌ 设置参数失败: {err}\n")
        self.task_mgr.submit(do_set, on_success)

    def _param_feedback_subwin(self, container_name, is_ros2, param_name, preset_values):
        sub = tk.Toplevel(self)
        sub.title(f"设置 {param_name}")
        sub.geometry("350x300")
        ttk.Label(sub, text=f"选择 {param_name} 的值", font=('Arial',10,'bold')).pack(pady=10)
        for v in preset_values:
            def send(val=v):
                self._set_ros_param(container_name, is_ros2, param_name, val)
                sub.destroy()
            ttk.Button(sub, text=v, command=send, width=15).pack(pady=5)
        ttk.Label(sub, text="或输入自定义值:").pack(pady=5)
        entry = ttk.Entry(sub, width=20)
        entry.pack(pady=5)
        def send_custom():
            v = entry.get().strip()
            if v:
                self._set_ros_param(container_name, is_ros2, param_name, v)
                sub.destroy()
        ttk.Button(sub, text="设置", command=send_custom).pack(pady=5)

    # -------------------- 镜像管理 --------------------
    def refresh_images_list(self):
        def do_refresh():
            return DockerManager.list_images()
        def on_success(images):
            for i in self.images_tree.get_children():
                self.images_tree.delete(i)
            for img in images:
                self.images_tree.insert("", tk.END, values=(img,))
            self.image_combo['values'] = images
        self.task_mgr.submit(do_refresh, on_success)

    def import_image(self):
        path = self.image_tar.get().strip()
        if not os.path.isfile(path):
            messagebox.showerror("错误","文件不存在")
            return
        def do_import():
            rc, out, err = DockerManager.load_image(path)
            return rc == 0, out + err
        def on_success(success, msg):
            self._safe_append(self.tool_out, f"{'✅' if success else '❌'} 导入镜像: {msg}\n")
            self.refresh_images_list()
        self.task_mgr.submit(do_import, on_success)

    def delete_image(self):
        sel = self.images_tree.selection()
        if not sel:
            return
        img = self.images_tree.item(sel[0])['values'][0]
        if not messagebox.askyesno("确认", f"删除镜像 {img}？"):
            return
        def do_delete():
            rc, _, err = DockerManager.remove_image(img)
            return rc == 0, err
        def on_success(ok, err):
            if ok:
                self._safe_append(self.tool_out, f"✅ 已删除镜像 {img}\n")
            else:
                self._safe_append(self.tool_out, f"❌ 删除失败: {err}\n")
            self.refresh_images_list()
        self.task_mgr.submit(do_delete, on_success)

    # -------------------- 监控面板 --------------------
    def _refresh_monitor(self):
        if not self._monitor_running or not self.winfo_exists():
            return
        if self._monitor_after_id:
            self.after_cancel(self._monitor_after_id)
            self._monitor_after_id = None
        def do_collect():
            return SystemMonitor.get_system_status()
        def on_success(data):
            sys_text, proc_data = data
            if self.sys_text.winfo_exists():
                self.sys_text.delete(1.0, tk.END)
                self.sys_text.insert(tk.END, sys_text)
                self.sys_text.see(tk.END)
            if self.proc_tree.winfo_exists():
                for item in self.proc_tree.get_children():
                    self.proc_tree.delete(item)
                for row in proc_data:
                    self.proc_tree.insert("", tk.END, values=row)
            if self._monitor_running and self.winfo_exists():
                self._monitor_after_id = self.after(3000, self._refresh_monitor)
        self.task_mgr.submit(do_collect, on_success)

    def kill_selected_process(self):
        selected = self.proc_tree.selection()
        if not selected:
            messagebox.showwarning("提示", "请先选择一个进程")
            return
        pid = self.proc_tree.item(selected[0])['values'][0]
        try:
            process = psutil.Process(int(pid))
            if messagebox.askyesno("确认", f"确定要终止进程 {pid} ({process.name()}) 吗？"):
                process.terminate()
                self._safe_append(self.tool_out, f"✅ 已发送终止信号给进程 {pid}\n")
                self._refresh_monitor()
        except Exception as e:
            self._safe_append(self.tool_out, f"❌ 无法终止进程: {e}\n")

    def show_proc_context_menu(self, event):
        item = self.proc_tree.identify_row(event.y)
        if item:
            self.proc_tree.selection_set(item)
            self.proc_menu.post(event.x_root, event.y_root)

    # -------------------- 工具箱方法 --------------------
    def show_installed_software(self):
        result = subprocess.run(["apt", "list", "--installed"], capture_output=True, text=True)
        win = tk.Toplevel(self)
        win.title("已安装软件列表")
        win.geometry("600x500")
        text_area = scrolledtext.ScrolledText(win, wrap=tk.WORD)
        text_area.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        text_area.insert(tk.END, result.stdout)
        text_area.config(state=tk.DISABLED)
        ttk.Button(win, text="关闭", command=win.destroy).pack(pady=10)

    def uninstall_software(self):
        win = tk.Toplevel(self)
        win.title("卸载软件")
        win.geometry("400x300")
        ttk.Label(win, text="请输入要卸载的软件包名称:").pack(pady=10)
        entry = ttk.Entry(win, width=50)
        entry.pack(pady=5)
        ttk.Label(win, text="示例: firefox, google-chrome-stable", foreground="gray").pack()
        def do_uninstall():
            pkg = entry.get().strip()
            if not pkg:
                messagebox.showwarning("提示", "请输入软件包名称")
                return
            if messagebox.askyesno("确认", f"确定要卸载 {pkg} 吗？"):
                self._run_apt_install_task(pkg, is_uninstall=True)
                win.destroy()
        ttk.Button(win, text="卸载", command=do_uninstall).pack(pady=20)

    def _run_apt_install_task(self, package, is_uninstall=False):
        def do_install():
            if is_uninstall:
                proc = run_sudo(["sudo", "apt", "remove", "-y", package], capture_output=True, text=True)
                return proc.returncode == 0, proc.stdout + proc.stderr
            else:
                cmds = [["sudo", "apt", "update"], ["sudo", "apt", "install", "-y", package]]
                logs = []
                for cmd in cmds:
                    proc = run_sudo(cmd, capture_output=True, text=True)
                    logs.append(proc.stdout + proc.stderr)
                    if proc.returncode != 0:
                        return False, "\n".join(logs)
                return True, "\n".join(logs)
        def on_success(ok, msg):
            self._safe_append(self.tool_out, f"{'✅' if ok else '❌'} {package}: {msg}\n")
        self.task_mgr.submit(do_install, on_success)

    def install_bleachbit(self): self._run_apt_install_task("bleachbit")
    def install_gnome_tweaks(self): self._run_apt_install_task("gnome-tweaks")
    def install_synaptic(self): self._run_apt_install_task("synaptic")
    def install_firefox(self): self._run_apt_install_task("firefox")
    def install_flameshot(self): self._run_apt_install_task("flameshot")
    def install_libreoffice(self): self._run_apt_install_task("libreoffice")
    def install_vlc(self): self._run_apt_install_task("vlc")
    def install_btop(self): self._run_apt_install_task("btop")
    def install_fzf(self): self._run_apt_install_task("fzf")
    def install_git(self): self._run_apt_install_task("git")
    def install_htop(self): self._run_apt_install_task("htop")
    def install_ripgrep(self): self._run_apt_install_task("ripgrep")
    def install_terminator_only(self): self._run_apt_install_task("terminator")
    def install_tmux(self): self._run_apt_install_task("tmux")
    def install_blender(self): self._run_apt_install_task("blender")
    def install_gimp(self): self._run_apt_install_task("gimp")
    def install_inkscape(self): self._run_apt_install_task("inkscape")
    def install_krita(self): self._run_apt_install_task("krita")
    def install_obs_studio(self): self._run_apt_install_task("obs-studio")
    def install_shotcut(self): self._run_apt_install_task("shotcut")
    def install_simplescreenrecorder(self): self._run_apt_install_task("simplescreenrecorder")
    def install_wine(self):
        def do_wine():
            run_sudo(["sudo", "dpkg", "--add-architecture", "i386"])
            run_sudo(["sudo", "apt", "update"])
            proc = run_sudo(["sudo", "apt", "install", "-y", "wine64", "wine32"], capture_output=True, text=True)
            return proc.returncode == 0, proc.stdout + proc.stderr
        def on_success(ok, msg):
            self._safe_append(self.tool_out, f"{'✅' if ok else '❌'} Wine: {msg}\n")
        self.task_mgr.submit(do_wine, on_success)

    def install_foxglove(self):
        download_dir = os.path.expanduser("~/下载")
        os.makedirs(download_dir, exist_ok=True)
        appimage_path = os.path.join(download_dir, "FoxgloveStudio.AppImage")
        def do_foxglove():
            if not os.path.exists(appimage_path):
                ret = subprocess.run(["wget", "-O", appimage_path, "https://github.com/foxglove/studio/releases/latest/download/FoxgloveStudio-x86_64.AppImage"], capture_output=True, text=True)
                if ret.returncode != 0:
                    return False, ret.stderr
            os.chmod(appimage_path, 0o755)
            return True, f"下载完成: {appimage_path}"
        def on_success(ok, msg):
            self._safe_append(self.tool_out, f"{'✅' if ok else '❌'} Foxglove: {msg}\n")
            if ok:
                messagebox.showinfo("下载完成", f"Foxglove AppImage 已下载到 {appimage_path}\n双击即可运行。")
        self.task_mgr.submit(do_foxglove, on_success)

    def install_chrome(self): self._install_deb("https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb", "google-chrome-stable")
    def install_todesk(self): self._install_deb("https://update.todesk.com/linux/todesk-v4.3.1.0-amd64.deb", "todesk")
    def install_sunlogin(self): self._install_deb("https://download.oray.com/sunlogin/linux/SunloginClient_11.0.0.44768_amd64.deb", "sunloginclient")
    def install_wps(self): self._install_deb("https://wdl1.pcfg.cache.wpscdn.com/wpsoffice/download/linux/wps-office_11.1.0.11719_amd64.deb", "wps-office")

    def _install_deb(self, url, package_name):
        def do_install():
            return SystemUtils.install_from_deb(url, package_name)
        def on_success(ok, msg):
            self._safe_append(self.tool_out, f"{'✅' if ok else '❌'} {package_name}: {msg}\n")
        self.task_mgr.submit(do_install, on_success)

    def change_software_source(self):
        sources = {"1": "mirrors.aliyun.com", "2": "mirrors.tuna.tsinghua.edu.cn", "3": "mirrors.ustc.edu.cn", "4": "mirrors.163.com", "5": "mirrors.huaweicloud.com"}
        win = tk.Toplevel(self)
        win.title("选择软件源")
        win.geometry("400x300")
        ttk.Label(win, text="请选择一个软件源（测速由系统自动检测，此处仅列出常用源）").pack(pady=10)
        listbox = tk.Listbox(win, height=5)
        for key, url in sources.items():
            listbox.insert(tk.END, f"{key}. {url}")
        listbox.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        def apply():
            sel = listbox.curselection()
            if sel:
                idx = sel[0] + 1
                selected_url = sources[str(idx)]
                def do_change():
                    return SystemUtils.change_software_source(selected_url)
                def on_success(ok, msg):
                    self._safe_append(self.tool_out, f"{'✅' if ok else '❌'} {msg}\n")
                    messagebox.showinfo("完成", f"已切换至 {selected_url} 源，并已执行 apt update")
                    win.destroy()
                self.task_mgr.submit(do_change, on_success)
            else:
                messagebox.showwarning("请选择", "请先选择一个源")
        ttk.Button(win, text="应用", command=apply).pack(pady=10)

    def install_docker(self):
        def do_docker():
            run_sudo(["sudo", "apt", "update"])
            proc = run_sudo(["sudo", "apt", "install", "-y", "docker.io"], capture_output=True, text=True)
            return proc.returncode == 0, proc.stdout + proc.stderr
        def on_success(ok, msg):
            self._safe_append(self.tool_out, f"{'✅' if ok else '❌'} Docker: {msg}\n")
        self.task_mgr.submit(do_docker, on_success)

    def install_ros(self):
        def do_ros():
            run_sudo(["sudo", "apt", "update"])
            proc = run_sudo(["sudo", "apt", "install", "-y", "ros-humble-desktop"], capture_output=True, text=True)
            return proc.returncode == 0, proc.stdout + proc.stderr
        def on_success(ok, msg):
            self._safe_append(self.tool_out, f"{'✅' if ok else '❌'} ROS2: {msg}\n")
        self.task_mgr.submit(do_ros, on_success)

    def install_vscode(self):
        if messagebox.askyesno("确认", "安装 VSCode?"):
            arch = os.uname().machine
            if arch != 'x86_64':
                messagebox.showerror("错误", "仅支持 x86_64 架构")
                return
            url = "https://code.visualstudio.com/sha/download?build=stable&os=linux-deb-x64"
            self._install_deb(url, "code")

    def _copy_folder_contents(self, src, dst, description=""):
        def do_copy():
            return SystemUtils.sync_folder(src, dst)
        def on_success(result):
            ok, msg = result
            self._safe_append(self.tool_out, f"{'✅' if ok else '❌'} {description}: {msg}\n")
        self.task_mgr.submit(do_copy, on_success)

    def _copy_certificates(self, cert_name):
        base_bk = os.path.expanduser("~/robotruck_ros2/Docker/bk")
        src_dir = os.path.join(base_bk, cert_name)
        dst_dir = os.path.expanduser("~/robotruck_ros2/install/simulation_launches/share/simulation_launches/config")
        def do_copy():
            return SystemUtils.copy_certificates(src_dir, dst_dir)
        def on_success(result):
            ok, msg = result
            self._safe_append(self.tool_out, f"{'✅' if ok else '❌'} {msg}\n")
        self.task_mgr.submit(do_copy, on_success)

    def sync_mock_truck(self):
        src = os.path.expanduser("~/robotruck_ros2/Docker/bk/mock_truck")
        dst = os.path.expanduser("~/robotruck_ros2/install/mock_truck/share/mock_truck")
        self._copy_folder_contents(src, dst, "同步 mock_truck")

    def sync_simulation_launches(self):
        src = os.path.expanduser("~/robotruck_ros2/Docker/bk/simulation_launches")
        dst = os.path.expanduser("~/robotruck_ros2/install/simulation_launches/share/simulation_launches")
        self._copy_folder_contents(src, dst, "同步 simulation_launches")

    def batch_start_gui_ros2(self):
        d = self.cfg["scripts_dir"].get()
        if not os.path.isdir(d):
            return messagebox.showerror("错误","ROS2脚本目录不存在")
        scripts = [f for f in os.listdir(d) if f.startswith("start_docker_ros2_") and f.endswith(".sh")]
        if not scripts:
            return messagebox.showwarning("警告","未找到ROS2启动脚本")
        win = tk.Toplevel(self)
        win.title("批量启动ROS2车辆")
        win.geometry("400x400")
        lb = tk.Listbox(win, selectmode=tk.MULTIPLE)
        lb.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        for s in scripts:
            lb.insert(tk.END, s)
        def start():
            for idx in lb.curselection():
                script = scripts[idx]
                def do_start():
                    subprocess.run(["bash", os.path.join(d, script)], capture_output=True)
                    return f"启动 {script}"
                def on_success(msg):
                    self._safe_append(self.tool_out, f"✅ {msg}\n")
                self.task_mgr.submit(do_start, on_success)
            # 延迟刷新容器列表
            self.after(2000, self.refresh_container_list)
            win.destroy()
        ttk.Button(win, text="启动选中", command=start).pack(pady=5)

    def remove_gpu_from_scripts_ros2(self):
        scripts_dir = self.cfg["scripts_dir"].get()
        if not os.path.isdir(scripts_dir):
            self._safe_append(self.tool_out, f"❌ ROS2脚本目录不存在: {scripts_dir}\n")
            return
        scripts = [f for f in os.listdir(scripts_dir) if f.startswith("start_docker_ros2_") and f.endswith(".sh")]
        if not scripts:
            self._safe_append(self.tool_out, "⚠️ 未找到任何 ROS2 启动脚本\n")
            return
        if not messagebox.askyesno("确认操作", f"将在 {scripts_dir} 目录下修改 {len(scripts)} 个ROS2脚本\n删除所有 --cpus、--memory、--gpus、--shm-size、--env=NVIDIA_* 参数，不备份。\n\n是否继续？"):
            return
        def do_remove():
            # 需要删除的参数行（正则匹配，忽略缩进和尾部反斜杠）
            patterns = [
                r'\s*--cpus=[\d\.]+\s*\\?\s*',
                r'\s*--memory=[\d\.]+g\s*\\?\s*',
                r'\s*--gpus\s+all\s*\\?\s*',
                r'\s*--shm-size=[\d\.]+g\s*\\?\s*',
                r'\s*--env=NVIDIA_VISIBLE_DEVICES=all\s*\\?\s*',
                r'\s*--env=NVIDIA_DRIVER_CAPABILITIES=all\s*\\?\s*',
                r'\s*--env=CUDA_VISIBLE_DEVICES=[\d\.]+\s*\\?\s*',
                r'\s*--env=TF_GPU_ALLOCATOR=cuda_malloc_async\s*\\?\s*',
            ]
            modified_count = 0
            for script in scripts:
                path = os.path.join(scripts_dir, script)
                with open(path, 'r', encoding='utf-8') as f:
                    lines = f.readlines()
                new_lines = []
                for line in lines:
                    # 检查是否匹配任何要删除的模式
                    matched = False
                    for pat in patterns:
                        if re.search(pat, line):
                            matched = True
                            break
                    if not matched:
                        new_lines.append(line)
                # 写入修改后的内容（不备份）
                with open(path, 'w', encoding='utf-8') as f:
                    f.writelines(new_lines)
                os.chmod(path, os.stat(path).st_mode | 0o111)
                modified_count += 1
            return modified_count
        def on_success(modified_count):
            self._safe_append(self.tool_out, f"★ 完成！共修改 {modified_count} 个ROS2脚本，未备份。\n")
            self.refresh_script_list()
        self.task_mgr.submit(do_remove, on_success)

    def sync_time_to_all_containers(self):
        """一键同步所有运行中容器的时间（复制宿主机 /etc/localtime 到容器内）"""
        def do_sync():
            try:
                # 获取所有运行中的容器（不过滤名称）
                containers = DockerManager.list_containers(running_only=True, filter_name=None)
                if not containers:
                    return False, "没有运行中的容器"

                success = []
                failed = []
                for c in containers:
                    name = c["name"]
                    cmd = ["docker", "cp", "/etc/localtime", f"{name}:/etc/localtime"]
                    try:
                        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
                        if proc.returncode == 0:
                            success.append(name)
                        else:
                            failed.append(f"{name} ({proc.stderr.strip()})")
                    except Exception as e:
                        failed.append(f"{name} ({str(e)})")

                msg = f"成功: {len(success)} 个容器\n"
                if success:
                    msg += "✅ " + ", ".join(success) + "\n"
                if failed:
                    msg += "❌ 失败: " + ", ".join(failed) + "\n"
                return True, msg
            except Exception as e:
                return False, f"同步过程中发生异常: {str(e)}"

        def on_success(result):
            ok, msg = result
            if ok:
                self._safe_append(self.tool_out, f"◷ 时间同步完成:\n{msg}\n")
                messagebox.showinfo("同步完成", msg)
            else:
                self._safe_append(self.tool_out, f"❌ 时间同步失败:\n{msg}\n")
                messagebox.showerror("同步失败", msg)

        self.task_mgr.submit(do_sync, on_success)

    def clean_bag_files(self):
        bag_dir = self.cfg["bag_storage"].get()
        def do_clean():
            return SystemUtils.clean_directory(bag_dir)
        def on_success(result):
            ok, msg = result
            self._safe_append(self.tool_out, f"{'✅' if ok else '❌'} {msg}\n")
        self.task_mgr.submit(do_clean, on_success)

    def clean_log_files(self):
        log_dir = self.cfg["logs_dir"].get()
        def do_clean():
            return SystemUtils.clean_directory(log_dir)
        def on_success(result):
            ok, msg = result
            self._safe_append(self.tool_out, f"{'✅' if ok else '❌'} {msg}\n")
        self.task_mgr.submit(do_clean, on_success)

    def open_bag_folder(self):
        bag_dir = self.cfg["bag_storage"].get()
        if not os.path.isdir(bag_dir):
            if messagebox.askyesno("目录不存在", f"Bag目录不存在：\n{bag_dir}\n是否创建？"):
                os.makedirs(bag_dir, exist_ok=True)
            else:
                return
        subprocess.run(["xdg-open", bag_dir])

    def open_log_folder(self):
        log_dir = self.cfg["logs_dir"].get()
        if not os.path.isdir(log_dir):
            if messagebox.askyesno("目录不存在", f"日志目录不存在：\n{log_dir}\n是否创建？"):
                os.makedirs(log_dir, exist_ok=True)
            else:
                return
        subprocess.run(["xdg-open", log_dir])

    def switch_cloud_config(self, target):
        # 云配置 IP 映射表（新增 192 环境）
        ip_map = {"106": "106.14.223.60", "139": "139.196.75.44", "192": "192.168.9.252"}
        if target not in ip_map:
            self._safe_append(self.tool_out, f"❌ 无效目标: {target}\n")
            return
        new_ip = ip_map[target]
        config_dir = self.cfg["config_dir"].get()
        def do_switch():
            return SystemUtils.switch_cloud_config(config_dir, new_ip)
        def on_success(result):
            ok, msg = result
            self._safe_append(self.tool_out, f"{'✅' if ok else '⚠️'} {msg}\n")
        self.task_mgr.submit(do_switch, on_success)

    # -------------------- 红绿灯模拟器入口 --------------------
    def open_traffic_light_dialog(self):
        """打开红绿灯配置窗口"""
        TrafficLightDialog(self)


if __name__ == "__main__":
    try:
        root = tk.Tk()
        app = App(root)
        app.pack(fill=tk.BOTH, expand=True)
        app.mainloop()
    except Exception as e:
        print(f"启动失败: {e}")
        import traceback
        traceback.print_exc()