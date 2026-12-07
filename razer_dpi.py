"""DPI access for the locally verified Viper V3 Pro control interface.

Independent codec using the public Razer 90-byte report format. The stage
table belongs to Synapse/the mouse. Only the current, volatile X/Y DPI is set.
"""
from contextlib import closing
from functools import reduce
import operator
import re
import time

import hid
from battery_backends.razer import build_request, normalize_reply


SUPPORTED_PIDS = (0x00c0, 0x00c1)
MAX_DPI = 35000


def supported(device):
    return device.vid == 0x1532 and device.pid in SUPPORTED_PIDS and device.kind == 'mouse'


def request(command, size, arguments=b''):
    packet = bytearray(build_request(0x1f, 0x04, command, size))
    if len(arguments) > size or size > 80:
        raise ValueError('DPI 请求长度无效')
    packet[8:8 + len(arguments)] = arguments
    packet[88] = reduce(operator.xor, packet[2:88], 0)
    return b'\0' + packet


def exchange(handle, command, size, arguments=b''):
    # A setter is sent once. If its acknowledgement is lost, readback decides
    # whether it took effect. Do not repeat a write based on another app's ACK.
    handle.send_feature_report(request(command, size, arguments))
    deadline = time.monotonic() + 1.2
    while time.monotonic() < deadline:
        time.sleep(0.06)
        packet = normalize_reply(handle.get_feature_report(0, 91))
        if packet is None or len(packet) != 90:
            continue
        if packet[1] != 0x1f or packet[6:8] != [4, command]:
            continue
        if packet[88] != reduce(operator.xor, packet[2:88], 0):
            continue
        if packet[0] == 1:
            continue
        if packet[0] != 2:
            raise ValueError('鼠标未接受 DPI 查询或设置，请唤醒鼠标后重试')
        if packet[2:5] != [0, 0, 0] or packet[5] != size:
            raise ValueError('DPI 状态应答格式不匹配')
        return bytes(packet[8:8 + size])
    raise TimeoutError('DPI 状态应答超时，请唤醒鼠标或稍后重试')


def read_state(handle):
    current = exchange(handle, 0x85, 7, b'\0')
    stages = exchange(handle, 0x86, 38, b'\1')
    count = stages[2]
    if not 1 <= count <= 5 or not 1 <= stages[1] <= count or stages[0] != 1:
        raise ValueError('鼠标未返回有效的雷云 DPI 档位')
    values = []
    for index in range(count):
        offset = 3 + 7 * index
        if stages[offset] != index + 1:
            raise ValueError('DPI 档位编号不匹配')
        values.append([int.from_bytes(stages[offset + 1:offset + 3], 'big'),
                       int.from_bytes(stages[offset + 3:offset + 5], 'big')])
    xy = [int.from_bytes(current[1:3], 'big'), int.from_bytes(current[3:5], 'big')]
    if current[0] != 0 or any(not 100 <= value <= MAX_DPI for pair in [xy, *values] for value in pair):
        raise ValueError('鼠标返回的 DPI 超出有效范围')
    return {'current': xy, 'stages': values}


def select_stage(handle, index, expected_stages):
    before = read_state(handle)
    if type(index) is not int or not 0 <= index < len(before['stages']):
        raise ValueError('请选择有效的 DPI 档位')
    if before['stages'] != expected_stages:
        raise ValueError('雷云档位已变化，请重新读取后选择')
    target = before['stages'][index]
    if before['current'] == target:
        return before
    args = b'\0' + target[0].to_bytes(2, 'big') + target[1].to_bytes(2, 'big') + bytes(2)
    try:
        exchange(handle, 0x05, 7, args)
    except (OSError, ValueError, TimeoutError):
        # The setting may have taken effect before a timeout or lost ACK.
        pass
    after = read_state(handle)
    if after['stages'] != before['stages']:
        raise ValueError('雷云档位在设置期间发生变化，请重新读取')
    if after['current'] != target:
        raise ValueError('鼠标回读的 DPI 与所选档位不一致，请重新读取')
    return after


def access(identity, index=None, expected_stages=None):
    if not isinstance(identity, str) or not re.fullmatch('[a-f0-9]{24}', identity):
        raise ValueError('设备标识无效')
    from inventory import enumerate_groups, decode_info
    from models import Device
    groups = [g for g in enumerate_groups({}) if g['device']['identity'] == identity]
    if len(groups) != 1 or not supported(Device.from_dict(groups[0]['device'])):
        raise ValueError('未找到已适配的雷蛇鼠标，请重新连接后刷新')
    candidates = [decode_info(i) for i in groups[0]['infos']
                  if i.get('interface_number') == 0 and i.get('usage_page') == 1 and i.get('usage') == 2]
    if len(candidates) != 1:
        raise ValueError('未找到唯一的鼠标 DPI 控制接口')
    with closing(hid.device()) as handle:
        handle.open_path(candidates[0]['path'])
        return read_state(handle) if index is None else select_stage(handle, index, expected_stages)
