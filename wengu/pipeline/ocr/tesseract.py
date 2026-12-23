"""Tesseract OCR 适配器（真实 OCR 引擎实现之一，依赖可选包 pytesseract + 系统 Tesseract）。"""

from __future__ import annotations

from PIL import Image

from ..contracts import OCRContext, OCREngine, OCREngineUnavailable, OCRResult


class TesseractEngine(OCREngine):
    name = "tesseract"

    def __init__(self, lang: str = "chi_sim+eng") -> None:
        self.lang = lang

    def recognize(self, image: Image.Image, context: OCRContext | None = None) -> OCRResult:
        try:
            import pytesseract
            from pytesseract import Output
        except ImportError as exc:
            raise OCREngineUnavailable(
                "未安装 Tesseract 适配器依赖 pytesseract。请运行："
                'pip install "wengu[ocr-tesseract]"；并安装 Tesseract-OCR 主程序（需包含 chi_sim 中文语言包）。'
            ) from exc

        rgb = image.convert("RGB")
        try:
            text = pytesseract.image_to_string(rgb, lang=self.lang)
            data = pytesseract.image_to_data(rgb, lang=self.lang, output_type=Output.DICT)
        except pytesseract.TesseractNotFoundError as exc:
            raise OCREngineUnavailable(
                "找不到 Tesseract 主程序 tesseract，请安装后将其加入系统 PATH，再重试。"
            ) from exc
        except Exception as exc:  # pragma: no cover - 依赖外部二进制，按实际错误提示
            message = str(exc)
            if "tesseract" in message.lower() or "chi_sim" in message.lower():
                raise OCREngineUnavailable(f"Tesseract 无法完成识别（请检查安装与 chi_sim 语言包）：{message}") from exc
            raise

        scores: list[float] = []
        texts = data.get("text", [])
        confs = data.get("conf", [])
        for raw_text, raw_conf in zip(texts, confs):
            if not str(raw_text).strip():
                continue
            try:
                conf = float(raw_conf)
            except (TypeError, ValueError):
                continue
            if conf >= 0:
                scores.append(conf / 100.0)
        confidence = round(sum(scores) / len(scores), 4) if scores else None
        return OCRResult(text=text.strip(), confidence=confidence, engine=self.name)
