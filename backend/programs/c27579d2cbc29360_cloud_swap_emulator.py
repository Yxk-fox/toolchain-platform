#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
仿云平台换电脚本（cloud_swap_emulator.py）

用途：在没有真实换电站（HD站未配置 StationId）的 mock 环境中，扮演"云平台"角色，
通过铲运 MQTT 通道直接给车端 DC 下发换电开始应答 / 换电结束指令，驱动：
    调度状态 15(换电中) -> 16(换电完成) -> 26(停止任务) -> 0(空闲)
并使 mock_vehicle 完成：下高压 -> turn_on_vehicle 上高压、SOC 置 100% -> 回空闲。

依据（decision_center 代码与 2026-10-21 fz_c50 实测日志）：
  1. 车端进入 15 换电中后，DC 主动发布：
       service/{sn}/request/start_swap_battery  {"timestamp": ...}
     云端正常应答：
       service/{sn}/response/start_swap_battery  成功 {} 或失败 {"error": "..."}
     注意：车端 _on_swapping 为空实现、response 处理已注释，该应答【当前不被车端消费】，
           仅用于平台侧留痕；换电是否结束只看 finish_swap_battery 指令。
  2. 换电结束（车端唯一认可的出口）：
       act_to/{project_id}/{sn}/c                {"method":"turn_on_vehicle", ...}  -> 混控上电，mock SOC=100
       command/{project_id}/{sn}/request/finish_swap_battery  {}                     -> 15 -> 16
       act_to/{project_id}/{sn}/c                {"method":"stop_auto_drive", ...}    -> 16 -> 26 -> 0
  3. 异常出口：
       command/{project_id}/{sn}/request/fail_swap_battery  {}                        -> 停止任务
  4. 鉴权（2026-10-21 实测）：
     - MQTT broker(28884) 实际只做 mTLS 双向证书校验：用本目录测试证书、任意/错误 token 均可连接
       （CONNACK rc=0），六个换电相关 topic 订阅均获 QoS1 授权；设备日志也证明 fz_c50_mock 用
       独立 client_id 发布的 command/act_to 下行消息被 DC 正常接收执行。
     - HTTPS 设备登录(1443/8900)在本机返回 3001（应用层鉴权，疑似 IP 白名单/证书轮换），不影响 MQTT；
       因此登录失败时脚本会告警并继续（可用 --no-login 跳过），project_id 用默认值或 --project-id 指定。
     - client_id 必须与 DC 的 client_id(=device_sn，如 fz_c50) 不同，否则会踢掉 DC 连接。
     - 若云端日后收紧 ACL（topic 上下行隔离/启用 token 强校验），本脚本将失效，需改用平台账号或真站。

用法示例（在仓库根目录执行，证书默认取仿真启动配置目录）：
  # 0) 仅测试 MQTT 连接（HTTP 登录在本机可能 3001，会告警后继续，不影响）
  python3 install/ros2mock迭代/cloud_swap_emulator.py login
  #    也可显式跳过 HTTP 登录：
  python3 install/ros2mock迭代/cloud_swap_emulator.py --no-login login

  # 1)【推荐】全自动：车端发 start_swap_battery 后自动回成功，检测到下高压事件后自动结束换电
  python3 install/ros2mock迭代/cloud_swap_emulator.py auto

  # 2) 只监听相关 topic（观察平台/车端报文，不发任何消息）
  python3 install/ros2mock迭代/cloud_swap_emulator.py listen

  # 3) 手动分步：先应答开始，再结束换电
  python3 install/ros2mock迭代/cloud_swap_emulator.py start
  python3 install/ros2mock迭代/cloud_swap_emulator.py finish

  # 4) 模拟换电失败（15 -> 停止任务）
  python3 install/ros2mock迭代/cloud_swap_emulator.py fail

  # 其他车辆 / 离线 token
  python3 install/ros2mock迭代/cloud_swap_emulator.py --sn fz_c55 auto
  python3 install/ros2mock迭代/cloud_swap_emulator.py --project-id 56955550355457 --token <device_token> finish
"""

import os
import sys
import ssl
import json
import time
import uuid
import argparse

import requests
import paho.mqtt.client as mqtt

try:
    requests.packages.urllib3.disable_warnings()
except Exception:
    pass

# ---------------- 默认参数（对应 install/simulation_launches/share/simulation_launches/config/cloud_fz_c50.yaml） ----------------
DEFAULT_SN = 'fz_c50'
DEFAULT_PROJECT_ID = '56955550355457'
DEFAULT_SERVER_URL = 'https://106.14.223.60:1443/'
DEFAULT_MQTT_HOST = '106.14.223.60'
DEFAULT_MQTT_PORT = 28884
DEFAULT_CERT_DIR = os.path.abspath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    '..', 'simulation_launches', 'share', 'simulation_launches', 'config'))
# mock 车进入换电中后 swap_duration(默认60s) 自行动作下高压；
# auto 模式优先等待 DC 的"电车未上高压"事件，等不到时用该兜底秒数结束换电
DEFAULT_FINISH_DELAY = 65.0
DEFAULT_ENGINE_DELAY = 3.0   # turn_on_vehicle 与 finish_swap_battery 间隔（保证 mock 完成上高压/SOC100）
DEFAULT_STOP_DELAY = 2.0     # finish_swap_battery 与 stop_auto_drive 间隔（实测约2.2s）


def log(msg):
    print('[%s] %s' % (time.strftime('%H:%M:%S'), msg), flush=True)


class CloudSwapEmulator(object):
    """仿云 MQTT 客户端"""

    def __init__(self, args):
        self.sn = args.sn
        self.server_url = args.server_url.rstrip('/')
        self.mqtt_host = args.mqtt_host
        self.mqtt_port = int(args.mqtt_port)
        self.cert_dir = args.cert_dir
        self.client_id = args.client_id or ('%s_mock_swap' % self.sn)
        self.project_id = args.project_id or DEFAULT_PROJECT_ID
        self.token = args.token or ''
        self.no_login = getattr(args, 'no_login', False)
        self.use_tls = not args.plaintext
        self.connected = False
        self._observed_topics = set()

        self.cert_file = os.path.join(self.cert_dir, 'clientcert.pem')
        self.key_file = os.path.join(self.cert_dir, 'clientkey.pem')
        self.ca_file = os.path.join(self.cert_dir, 'cacert.pem')
        for f in (self.cert_file, self.key_file, self.ca_file):
            if not os.path.exists(f):
                raise RuntimeError('证书文件不存在: %s（请用 --cert-dir 指定）' % f)
        if self.client_id == self.sn:
            raise RuntimeError('client_id(%s) 不能与 DC 的 client_id(%s) 相同，否则会踢掉车端连接'
                               % (self.client_id, self.sn))

        self.client = mqtt.Client(client_id=self.client_id, clean_session=True, transport='tcp')
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        # auto 模式可替换该回调
        self.message_hook = None

    # ---------------- 登录换 token ----------------
    def login(self, strict=False):
        """POST /shovel/api/v3/device/login （mTLS），获取 token / project_id。
        MQTT 实测只校验 mTLS 证书、不校验 token，故登录失败默认只告警不中断（strict 时抛错）。"""
        if self.no_login:
            log('已指定 --no-login，跳过设备登录（MQTT 走 mTLS 证书鉴权）')
            return
        if self.token:
            log('使用外部传入 token，跳过登录')
            return
        url = '%s/shovel/api/v3/device/login' % self.server_url
        log('设备登录: %s  sn=%s' % (url, self.sn))
        try:
            resp = requests.post(url, data=json.dumps({'sn': self.sn}),
                                 cert=(self.cert_file, self.key_file), verify=False, timeout=10)
            body = resp.json()
        except Exception as e:
            msg = '设备登录请求异常: %s' % e
            if strict:
                raise RuntimeError(msg)
            log('警告: %s；继续用 mTLS 证书直连 MQTT（token 留空）' % msg)
            return
        if resp.status_code != 200 or body.get('code', -1) != 2000:
            msg = '登录失败: status=%s body=%s' % (resp.status_code, resp.text[:200])
            if strict:
                raise RuntimeError(msg)
            log('警告: %s' % msg)
            log('MQTT broker 实测仅校验 mTLS 证书，继续直连（如连接被拒请改用 --token）')
            return
        data = body['data']
        self.token = data['token']
        self.project_id = str(data['project_id'])
        log('登录成功: project_id=%s device_id=%s token=%s...'
            % (self.project_id, data.get('device_id'), self.token[:16]))

    # ---------------- MQTT 连接 ----------------
    def connect(self, keepalive=30):
        if self.use_tls:
            self.client.tls_set(ca_certs=self.ca_file,
                                certfile=self.cert_file, keyfile=self.key_file,
                                cert_reqs=ssl.CERT_REQUIRED, tls_version=ssl.PROTOCOL_TLS)
            self.client.tls_insecure_set(True)  # 与车端一致，不做 hostname 校验
        self.client.username_pw_set(username=self.project_id, password=self.token or 'cert_only')
        log('连接 MQTT: %s:%s  client_id=%s  tls=%s'
            % (self.mqtt_host, self.mqtt_port, self.client_id, self.use_tls))
        self.client.connect(self.mqtt_host, port=self.mqtt_port, keepalive=keepalive)
        self.client.loop_start()
        for _ in range(50):
            if self.connected:
                return
            time.sleep(0.1)
        raise RuntimeError('MQTT 连接超时（检查证书/token/网络）')

    def disconnect(self):
        try:
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:
            pass

    def _on_connect(self, client, userdata, flags, rc):
        if rc == mqtt.CONNACK_ACCEPTED:
            self.connected = True
            log('MQTT 已连接（不影响 DC 的 %s 连接）' % self.sn)
        else:
            log('MQTT 连接被拒: rc=%s %s' % (rc, mqtt.connack_string(rc)))

    def _on_disconnect(self, client, userdata, rc):
        self.connected = False
        log('MQTT 断开: rc=%s' % rc)

    def _on_message(self, client, userdata, msg):
        try:
            payload = msg.payload.decode('utf-8')
        except Exception:
            payload = str(msg.payload)
            log('<< [%s] %s' % (msg.topic, payload[:500]))
        if msg.topic not in self._observed_topics:
            self._observed_topics.add(msg.topic)
        if self.message_hook is None:
            log('<< [%s] %s' % (msg.topic, payload[:500]))
        else:
            self.message_hook(msg.topic, payload)

    # ---------------- topic 构造 ----------------
    @property
    def t_act_to(self):
        return 'act_to/%s/%s/c' % (self.project_id, self.sn)

    @property
    def t_service_req(self):
        return 'service/%s/request/start_swap_battery' % self.sn

    @property
    def t_service_resp(self):
        return 'service/%s/response/start_swap_battery' % self.sn

    @property
    def t_finish(self):
        return 'command/%s/%s/request/finish_swap_battery' % (self.project_id, self.sn)

    @property
    def t_fail(self):
        return 'command/%s/%s/request/fail_swap_battery' % (self.project_id, self.sn)

    @property
    def t_trigger_event(self):
        return 'report/%s/trigger_event/%s' % (self.project_id, self.sn)

    def subscribe_observe(self):
        """订阅换电相关 topic（监听用；是否被 broker ACL 允许以实际连接为准）"""
        topics = [
            self.t_service_req,
            self.t_service_resp,
            'service/%s/request/+' % self.sn,
            'command/%s/%s/request/+' % (self.project_id, self.sn),
            self.t_act_to,
            'bridge/act_back/%s/%s' % (self.project_id, self.sn),
            self.t_trigger_event,
        ]
        for t in dict.fromkeys(topics):
            self.client.subscribe(t, qos=1)
        log('已订阅:\n  %s' % '\n  '.join(sorted(set(topics))))

    # ---------------- 仿云指令 ----------------
    def publish(self, topic, payload):
        info = self.client.publish(topic, payload=json.dumps(payload, ensure_ascii=False), qos=1)
        info.wait_for_publish(timeout=5)
        log('>> [%s] %s' % (topic, json.dumps(payload, ensure_ascii=False)))
        return info

    def _act(self, method):
        return self.publish(self.t_act_to, {
            'method': method,
            'params': [],
            'user_id': 0,
            'timestamp': time.time(),
            'control_id': 'mockcloud_%s_%s' % (method, uuid.uuid4().hex[:12]),
        })

    def reply_start_swap_success(self):
        """应答车端 start_swap_battery 成功（车端当前不消费，仅平台留痕用）"""
        self.publish(self.t_service_resp, {})

    def finish_swap(self, engine_delay=DEFAULT_ENGINE_DELAY, stop_delay=DEFAULT_STOP_DELAY):
        """结束换电：上高压(SOC100) -> 15->16 -> 16->26->0"""
        log('==== 仿云结束换电序列开始 ====')
        self._act('turn_on_vehicle')
        log('等待 %.1fs 混控上电（mock 将 key=ON/epower=READY、SOC=100）' % engine_delay)
        time.sleep(engine_delay)
        self.publish(self.t_finish, {})
        log('等待 %.1fs DC 跳转 15 -> 16' % stop_delay)
        time.sleep(stop_delay)
        self._act('stop_auto_drive')
        log('==== 结束换电序列已发完，预期 16 -> 26 -> 0(空闲) ====')

    def fail_swap(self):
        """模拟平台通知换电失败：15 -> 停止任务"""
        self.publish(self.t_fail, {})

    def start_task_swap(self, params_json_file):
        """可选：下发 104 换电任务（去换电）。
        params 必须含平台地图的 target_point_id / target_point_data / route_ids，
        无法凭空伪造，故由 JSON 文件提供，格式见 decision_center/api/mqtt_api.py start_task 示例。"""
        with open(params_json_file, 'r', encoding='utf-8') as f:
            params = json.load(f)
        self.publish('command/%s/%s/request/start_task' % (self.project_id, self.sn),
                     {'params': params})


def cmd_login(emu, args):
    emu.connect()
    time.sleep(1)
    log('MQTT 连接验证通过')
    emu.disconnect()


def cmd_listen(emu, args):
    emu.connect()
    emu.subscribe_observe()
    log('监听中，Ctrl+C 退出 ...')
    while True:
        time.sleep(1)


def cmd_start(emu, args):
    emu.connect()
    emu.reply_start_swap_success()
    time.sleep(1)
    emu.disconnect()


def cmd_finish(emu, args):
    emu.connect()
    emu.finish_swap(args.engine_delay, args.stop_delay)
    time.sleep(2)
    emu.disconnect()


def cmd_fail(emu, args):
    emu.connect()
    emu.fail_swap()
    time.sleep(1)
    emu.disconnect()


def cmd_start_task(emu, args):
    emu.connect()
    emu.start_task_swap(args.task_file)
    time.sleep(1)
    emu.disconnect()


def cmd_auto(emu, args):
    """全自动：监听车端 start_swap_battery -> 回成功 -> 等下高压 -> 结束换电"""
    state = {'replied': False, 'power_off_seen': False, 'start_req_time': 0.0, 'finished': False}

    def hook(topic, payload):
        log('<< [%s] %s' % (topic, payload[:300]))
        if topic == emu.t_service_req and not state['replied']:
            state['replied'] = True
            state['start_req_time'] = time.time()
            log('收到车端 start_swap_battery，回成功应答')
            emu.reply_start_swap_success()
        elif topic == emu.t_trigger_event:
            try:
                data = json.loads(payload)
            except Exception:
                data = {}
            if '未上高压' in str(data.get('desc', '')):
                state['power_off_seen'] = True
                log('检测到车端下高压事件（mock swap_duration 到期）')

    emu.message_hook = hook
    emu.connect()
    # 订阅 start_swap 请求与下高压事件；其余报文也一并订阅便于观察
    emu.subscribe_observe()
    log('全自动模式就绪：请在平台/调度侧下发换电任务，脚本将自动应答并在换电后收尾（Ctrl+C 退出）')

    while True:
        time.sleep(0.5)
        if state['replied'] and not state['finished']:
            if state['power_off_seen']:
                log('已检测到下高压，%.1fs 后发送结束换电序列' % args.after_poweroff_delay)
                time.sleep(args.after_poweroff_delay)
                emu.finish_swap(args.engine_delay, args.stop_delay)
                state['finished'] = True
                log('自动换电流程完成，可继续监听，Ctrl+C 退出')
            elif time.time() - state['start_req_time'] > args.finish_delay:
                log('未收到下高压事件，兜底等待 %.0fs 已到，发送结束换电序列' % args.finish_delay)
                emu.finish_swap(args.engine_delay, args.stop_delay)
                state['finished'] = True
                log('自动换电流程完成，可继续监听，Ctrl+C 退出')


def build_parser():
    p = argparse.ArgumentParser(description='仿云平台换电开始/结束脚本（mock 环境）',
                                formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument('--sn', default=DEFAULT_SN, help='设备序列号（topic 中使用小写）')
    p.add_argument('--server-url', default=DEFAULT_SERVER_URL, help='铲运 HTTPS 网关（设备登录换 token）')
    p.add_argument('--mqtt-host', default=DEFAULT_MQTT_HOST)
    p.add_argument('--mqtt-port', default=DEFAULT_MQTT_PORT, type=int)
    p.add_argument('--cert-dir', default=DEFAULT_CERT_DIR, help='clientcert/clientkey/cacert 所在目录')
    p.add_argument('--project-id', default='', help='项目ID，默认 %s（登录成功时自动覆盖）' % DEFAULT_PROJECT_ID)
    p.add_argument('--token', default='', help='外部直接传入 device_token（跳过登录）')
    p.add_argument('--no-login', action='store_true', help='跳过 HTTPS 登录，仅凭 mTLS 证书直连 MQTT（实测可用）')
    p.add_argument('--client-id', default='', help='MQTT client_id，默认 {sn}_mock_swap（勿与车端相同）')
    p.add_argument('--plaintext', action='store_true', help='MQTT 不使用 TLS（本地 broker 调试用）')

    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('login', help='登录并验证 MQTT 连接')
    sub.add_parser('listen', help='只监听换电相关报文')
    sub.add_parser('start', help='应答 start_swap_battery 成功')
    sp_finish = sub.add_parser('finish', help='结束换电：turn_on_vehicle + finish_swap_battery + stop_auto_drive')
    sp_finish.add_argument('--engine-delay', type=float, default=DEFAULT_ENGINE_DELAY)
    sp_finish.add_argument('--stop-delay', type=float, default=DEFAULT_STOP_DELAY)
    sub.add_parser('fail', help='下发换电失败指令 fail_swap_battery')
    sp_task = sub.add_parser('start-task', help='（可选）下发 104 换电任务，params 从 JSON 文件读')
    sp_task.add_argument('task_file', help='JSON 文件，内容为 start_task 的 params 对象')
    sp_auto = sub.add_parser('auto', help='全自动：自动应答开始 + 检测下高压后自动结束')
    sp_auto.add_argument('--finish-delay', type=float, default=DEFAULT_FINISH_DELAY,
                         help='未检测到下高压事件时，start_swap 后兜底结束秒数')
    sp_auto.add_argument('--after-poweroff-delay', type=float, default=2.0,
                         help='检测到下高压事件后再等多少秒结束（模拟换电池作业时间）')
    sp_auto.add_argument('--engine-delay', type=float, default=DEFAULT_ENGINE_DELAY)
    sp_auto.add_argument('--stop-delay', type=float, default=DEFAULT_STOP_DELAY)
    return p


def main():
    args = build_parser().parse_args()
    emu = CloudSwapEmulator(args)
    handlers = {
        'login': cmd_login,
        'listen': cmd_listen,
        'start': cmd_start,
        'finish': cmd_finish,
        'fail': cmd_fail,
        'start-task': cmd_start_task,
        'auto': cmd_auto,
    }
    try:
        # HTTP 登录失败只告警（实测 MQTT 走 mTLS 证书鉴权，不校验 token）
        emu.login()
        handlers[args.command](emu, args)
    except KeyboardInterrupt:
        log('已退出')
    except Exception as e:
        log('错误: %s' % e)
        sys.exit(1)


if __name__ == '__main__':
    main()
