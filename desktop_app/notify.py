"""
macOS 桌面通知 — 高分匹配提醒。
使用 osascript 调用原生通知中心 (无需额外依赖)。
"""
import subprocess


def show_alert(alert: dict):
    """弹出 macOS 原生通知"""
    code = alert.get("code", "?")
    seg_label = alert.get("seg_label", "")
    score = alert.get("score", 0)

    title = f"🔔 形态匹配: {code}"
    body = f"{seg_label} — 相似度 {score}%"
    contour = alert.get("contour_score", 0)
    skeleton = alert.get("skeleton_score", 0)
    dtw = alert.get("dtw_score", 0)
    subtitle = f"轮廓{contour}% 骨架{skeleton}% 纹理{dtw}%"

    script = f'''
    display notification "{body}" with title "{title}" subtitle "{subtitle}" sound name "Glass"
    '''
    try:
        subprocess.run(["osascript", "-e", script], check=False, timeout=5)
    except Exception:
        pass
