"""真实 OCR 适配器的离线单测：用假模块隔离 pytesseract / paddleocr / numpy，不依赖真实引擎。"""

from __future__ import annotations

import sys
import types
from fractions import Fraction

import pytest
from PIL import Image

from wengu.pipeline.contracts import OCREngineUnavailable, OCRResult
from wengu.pipeline.ocr.paddle import PaddleOCREngine, _extract_lines
from wengu.pipeline.ocr.tesseract import TesseractEngine


def _image(mode: str = "RGB") -> Image.Image:
    return Image.new(mode, (12, 8), "white")


# ---------------------------------------------------------------------------
# Tesseract 适配器
# ---------------------------------------------------------------------------
def _install_fake_pytesseract(monkeypatch, *, text: str = "  1. 计算：1 + 1 = 2。 \n", data: dict | None = None):
    fake = types.ModuleType("pytesseract")

    class TesseractNotFoundError(Exception):
        pass

    class TesseractError(Exception):
        pass

    fake.Output = types.SimpleNamespace(DICT="dict")
    fake.TesseractNotFoundError = TesseractNotFoundError
    fake.TesseractError = TesseractError
    calls: dict[str, list[dict]] = {"string": [], "data": []}
    state: dict[str, Exception | None] = {"string_error": None, "data_error": None}

    def image_to_string(image, lang=None, **kwargs):
        calls["string"].append({"mode": image.mode, "size": image.size, "lang": lang})
        if state["string_error"] is not None:
            raise state["string_error"]
        return text

    def image_to_data(image, lang=None, output_type=None, **kwargs):
        calls["data"].append(
            {"mode": image.mode, "size": image.size, "lang": lang, "output_type": output_type}
        )
        if state["data_error"] is not None:
            raise state["data_error"]
        return data if data is not None else {"text": ["1.", "计算：", "1 + 1 = 2。"], "conf": ["90", "80", "70"]}

    fake.image_to_string = image_to_string
    fake.image_to_data = image_to_data
    monkeypatch.setitem(sys.modules, "pytesseract", fake)
    return types.SimpleNamespace(
        module=fake, calls=calls, state=state, NotFound=TesseractNotFoundError, Error=TesseractError
    )


def test_tesseract_parses_text_and_average_confidence(monkeypatch):
    fake = _install_fake_pytesseract(monkeypatch)
    result = TesseractEngine(lang="chi_sim").recognize(_image("RGBA"))
    assert isinstance(result, OCRResult)
    assert result.text == "1. 计算：1 + 1 = 2。"
    assert result.confidence == pytest.approx(0.8)  # (0.90 + 0.80 + 0.70) / 3
    assert result.engine == "tesseract"
    assert fake.calls["string"] == [{"mode": "RGB", "size": (12, 8), "lang": "chi_sim"}]
    assert fake.calls["data"] == [
        {"mode": "RGB", "size": (12, 8), "lang": "chi_sim", "output_type": "dict"}
    ]


def test_tesseract_confidence_edge_cases(monkeypatch):
    # 空白文本、负置信度、非数字置信度都忽略；无有效分数 → confidence=None
    fake = _install_fake_pytesseract(
        monkeypatch,
        text="   \n",
        data={"text": ["", "  ", "负分", "坏值"], "conf": ["0", "95", "-1", "abc"]},
    )
    result = TesseractEngine().recognize(_image("L"))
    assert result.text == "" and result.confidence is None
    assert fake.calls["string"][0]["lang"] == "chi_sim+eng"  # 默认语言包
    assert fake.calls["data"][0]["output_type"] == "dict"

    # conf=0 是有效分数（0 分也计入平均）；缺失 conf 键 → None
    _install_fake_pytesseract(monkeypatch, text="题", data={"text": ["A", "B"], "conf": ["0", "50"]})
    result = TesseractEngine().recognize(_image())
    assert result.confidence == pytest.approx(0.25)
    _install_fake_pytesseract(monkeypatch, text="题", data={})
    result = TesseractEngine().recognize(_image())
    assert result.text == "题" and result.confidence is None


def test_tesseract_missing_dependency_and_backend_errors(monkeypatch):
    monkeypatch.setitem(sys.modules, "pytesseract", None)
    with pytest.raises(OCREngineUnavailable, match="pytesseract"):
        TesseractEngine().recognize(_image())

    fake = _install_fake_pytesseract(monkeypatch)
    fake.state["string_error"] = fake.NotFound("tesseract is not installed or it's not in your PATH")
    with pytest.raises(OCREngineUnavailable, match="找不到 Tesseract 主程序"):
        TesseractEngine().recognize(_image())

    fake.state["string_error"] = fake.Error("Failed loading language 'chi_sim'")
    with pytest.raises(OCREngineUnavailable, match="chi_sim"):
        TesseractEngine().recognize(_image())

    fake.state["string_error"] = None
    fake.state["data_error"] = fake.NotFound("missing")
    with pytest.raises(OCREngineUnavailable, match="找不到 Tesseract 主程序"):
        TesseractEngine().recognize(_image())

    fake.state["data_error"] = RuntimeError("unexpected boom")
    with pytest.raises(RuntimeError, match="unexpected boom"):
        TesseractEngine().recognize(_image())


# ---------------------------------------------------------------------------
# PaddleOCR 适配器
# ---------------------------------------------------------------------------
class _FakeArray:
    def __init__(self, image: Image.Image) -> None:
        self.image = image

    def __getitem__(self, key):
        return self

    def copy(self):
        return self


def _install_fake_numpy(monkeypatch):
    module = types.ModuleType("numpy")
    seen: list[Image.Image] = []

    def asarray(image):
        seen.append(image)
        return _FakeArray(image)

    module.asarray = asarray
    # 兼容 pytest.approx 在 import numpy 成功后调用的 isscalar 探测
    module.isscalar = lambda obj: isinstance(obj, (int, float, bool, complex, str, bytes))
    monkeypatch.setitem(sys.modules, "numpy", module)
    return seen


def _install_fake_paddleocr(monkeypatch, *, raw=None, init_behavior=None, method: str = "ocr"):
    module = types.ModuleType("paddleocr")
    record: dict[str, list] = {"init_calls": [], "ocr_inputs": []}

    class FakePaddleOCR:
        def __init__(self, **kwargs):
            record["init_calls"].append(kwargs)
            if init_behavior is not None:
                init_behavior(kwargs)
            self.method_name = method

        def __getattr__(self, name):
            if name == self.method_name:

                def run(array):
                    record["ocr_inputs"].append(array)
                    value = raw(array) if callable(raw) else raw
                    if isinstance(value, Exception):
                        raise value
                    return value

                return run
            raise AttributeError(name)

    module.PaddleOCR = FakePaddleOCR
    monkeypatch.setitem(sys.modules, "paddleocr", module)
    return record


def test_paddle_parses_v2_nested_format_and_reuses_instance(monkeypatch):
    seen_images = _install_fake_numpy(monkeypatch)
    boxes = [[0, 0], [10, 0], [10, 5], [0, 5]]
    raw = [
        [boxes, ("第一行 题干", 0.9)],
        [boxes, ("第二行 题干", 0.7)],
        [None, None],
    ]
    record = _install_fake_paddleocr(monkeypatch, raw=raw)
    engine = PaddleOCREngine()
    result = engine.recognize(_image("L"))
    assert result.text == "第一行 题干\n第二行 题干"
    assert result.confidence is not None and abs(result.confidence - 0.8) < 1e-9
    assert result.engine == "paddleocr"
    assert record["init_calls"] == [{"use_angle_cls": True, "lang": "ch", "show_log": False}]
    assert len(record["ocr_inputs"]) == 1
    assert record["ocr_inputs"][0].image.mode == "RGB"
    assert len(seen_images) == 1

    # 第二次识别复用已加载实例（模型只加载一次）
    second = engine.recognize(_image())
    assert second.text == "第一行 题干\n第二行 题干"
    assert len(record["init_calls"]) == 1
    assert len(record["ocr_inputs"]) == 2


def test_paddle_parses_v3_dict_and_object_formats(monkeypatch):
    _install_fake_numpy(monkeypatch)

    class OcrResult:
        rec_texts = ["对象行"]
        rec_scores = [0.6]

    raw = [
        {"rec_texts": ["字典行一", "", "  "], "rec_scores": [0.8, 1.0, 0.9]},
        OcrResult(),
    ]
    _install_fake_paddleocr(monkeypatch, raw=raw)
    result = PaddleOCREngine(lang="ch").recognize(_image())
    assert result.text == "字典行一\n对象行"
    assert result.confidence is not None and abs(result.confidence - 0.7) < 1e-9  # (0.8 + 0.6) / 2


def test_paddle_numeric_score_conversion_and_missing_scores(monkeypatch):
    _install_fake_numpy(monkeypatch)
    boxes = [[0, 0], [1, 0], [1, 1], [0, 1]]

    # 置信度为 Fraction（非内置 int/float 但可转 float，模拟 numpy 标量等数值类型）
    _install_fake_paddleocr(monkeypatch, raw=[[boxes, ("分数题", Fraction(9, 10))]])
    result = PaddleOCREngine().recognize(_image())
    assert result.text == "分数题"
    assert result.confidence is not None and abs(result.confidence - 0.9) < 1e-9

    # 3.x：非法分数（bool / None）→ 保留文本，置信度 None
    _install_fake_paddleocr(
        monkeypatch,
        raw=[{"rec_texts": ["无分数题", "布尔分数题"], "rec_scores": [None, True]}],
    )
    result = PaddleOCREngine().recognize(_image())
    assert result.text == "无分数题\n布尔分数题" and result.confidence is None

    # 3.x：缺少 rec_scores 字段 → 文本保留，置信度 None
    _install_fake_paddleocr(monkeypatch, raw={"rec_texts": ["缺省分数"]})
    result = PaddleOCREngine().recognize(_image())
    assert result.text == "缺省分数" and result.confidence is None


def test_paddle_extract_lines_tolerates_unknown_shapes():
    assert _extract_lines(None) == []
    assert _extract_lines([]) == []
    assert _extract_lines("绝对不是列表") == []
    assert _extract_lines(123) == []
    assert _extract_lines([("扁平行", 0.5), None, ({}, [])]) == [("扁平行", 0.5)]
    # 2.x 行结构但分数非法 → 不产生假行；空文本不产出空行
    assert _extract_lines([[[0, 0]], ("   ", 0.9)]) == []
    assert _extract_lines([[[0, 0]], ("坏分数", "not-a-number")]) == []


def test_paddle_supports_predict_generator_results(monkeypatch):
    _install_fake_numpy(monkeypatch)

    def make_results(array):
        return ({"rec_texts": ["生成器行一"], "rec_scores": [0.75]} for _ in range(1))

    record = _install_fake_paddleocr(monkeypatch, raw=make_results, method="predict")
    result = PaddleOCREngine().recognize(_image())
    assert result.text == "生成器行一"
    assert result.confidence is not None and abs(result.confidence - 0.75) < 1e-9
    assert len(record["init_calls"]) == 1 and len(record["ocr_inputs"]) == 1


def test_paddle_constructor_falls_back_for_v3_kwargs(monkeypatch):
    _install_fake_numpy(monkeypatch)

    def init_behavior(kwargs):
        if "use_angle_cls" in kwargs:
            raise TypeError("unexpected keyword argument 'use_angle_cls'")

    record = _install_fake_paddleocr(
        monkeypatch, raw=[{"rec_texts": ["回退版"], "rec_scores": [0.5]}], init_behavior=init_behavior
    )
    result = PaddleOCREngine(lang="ch").recognize(_image())
    assert result.text == "回退版"
    assert result.confidence is not None and abs(result.confidence - 0.5) < 1e-9
    assert record["init_calls"] == [
        {"use_angle_cls": True, "lang": "ch", "show_log": False},
        {"lang": "ch"},
    ]


def test_paddle_error_paths(monkeypatch):
    # 缺 paddleocr 包
    monkeypatch.setitem(sys.modules, "paddleocr", None)
    with pytest.raises(OCREngineUnavailable, match="PaddleOCR"):
        PaddleOCREngine().recognize(_image())

    # 缺 numpy
    _install_fake_numpy(monkeypatch)
    _install_fake_paddleocr(monkeypatch, raw=[{"rec_texts": ["x"]}])
    monkeypatch.setitem(sys.modules, "numpy", None)
    with pytest.raises(OCREngineUnavailable, match="numpy"):
        PaddleOCREngine().recognize(_image())

    # 识别调用抛异常 → 包装为 OCREngineUnavailable
    _install_fake_numpy(monkeypatch)
    _install_fake_paddleocr(monkeypatch, raw=RuntimeError("模型推理失败"))
    with pytest.raises(OCREngineUnavailable, match="PaddleOCR 识别失败"):
        PaddleOCREngine().recognize(_image())

    # 初始化抛异常（例如模型下载失败）→ 包装为 OCREngineUnavailable
    _install_fake_numpy(monkeypatch)

    def init_behavior(kwargs):
        raise RuntimeError("model download failed")

    _install_fake_paddleocr(monkeypatch, raw=[], init_behavior=init_behavior)
    with pytest.raises(OCREngineUnavailable, match="初始化失败"):
        PaddleOCREngine().recognize(_image())

    # 实例既没有 ocr() 也没有 predict()
    _install_fake_numpy(monkeypatch)
    module = types.ModuleType("paddleocr")

    class NoMethod:
        def __init__(self, **kwargs):
            pass

    module.PaddleOCR = NoMethod
    monkeypatch.setitem(sys.modules, "paddleocr", module)
    with pytest.raises(OCREngineUnavailable, match=r"缺少 ocr\(\)/predict\(\)"):
        PaddleOCREngine().recognize(_image())
