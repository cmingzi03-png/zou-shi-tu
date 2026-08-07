"""
极简内部事件总线 — 解耦 CTP 数据层 / 匹配引擎 / UI 通知层。

事件类型:
- "bar.complete"     → (contract_id, bar_dict)
- "match.high_score" → (alert_dict)
- "ctp.connected"    → ()
- "ctp.disconnected" → (reason_code,)
"""
from collections import defaultdict

_subscribers: dict[str, list] = defaultdict(list)


def subscribe(event_type: str, callback):
    """订阅事件。callback 接收 *args"""
    if callback not in _subscribers[event_type]:
        _subscribers[event_type].append(callback)


def unsubscribe(event_type: str, callback):
    """取消订阅"""
    if callback in _subscribers.get(event_type, []):
        _subscribers[event_type].remove(callback)


def emit(event_type: str, *args):
    """发布事件到所有订阅者"""
    for cb in _subscribers.get(event_type, []):
        try:
            cb(*args)
        except Exception as e:
            print(f"[EventBus] {event_type} handler error: {e}")
