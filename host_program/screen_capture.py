"""Capture the host's interactive desktop only on an explicit management request."""
import base64
import io
import os


def capture_host_screen():
    try:
        from PIL import ImageGrab
        image = ImageGrab.grab(all_screens=True, **(
            {"xdisplay": os.environ.get("DISPLAY")} if os.name != "nt" else {}))
        image.thumbnail((1280, 720))
        output = io.BytesIO()
        image.convert("RGB").save(output, "JPEG", quality=65)
        return {"ok": True, "width": image.width, "height": image.height,
                "format": "jpeg", "image_base64": base64.b64encode(output.getvalue()).decode("ascii")}
    except Exception as exc:
        return {"ok": False, "error": "无法截取主机桌面（需活动图形会话）：" + str(exc)[:160]}
