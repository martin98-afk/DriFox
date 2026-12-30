"""可选的本地 ONNX 句向量。无配置时不导入数值库，不请求网络。"""

from __future__ import annotations

import os
import threading
import weakref
from importlib import import_module
from pathlib import Path

from loguru import logger

from ..loaders._deferred_tools import IdleCache

_BUILD = threading.BoundedSemaphore(2)
_BATCH = 32


class _Encoder:
    """接收 BERT 系列分词输入，支持句向量或按 attention mask 均值池化的词向量。"""

    def __init__(self, path):
        self.np = import_module("numpy")
        runtime = import_module("onnxruntime")
        self.tokenizer = import_module("tokenizers").Tokenizer.from_file(str(path / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=128)
        pad = self.tokenizer.token_to_id("<pad>")
        self.tokenizer.enable_padding(pad_id=pad if pad is not None else self.tokenizer.token_to_id("[PAD]") or 0)
        options = runtime.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.model = runtime.InferenceSession(str(path / "model.onnx"), options, providers=["CPUExecutionProvider"])
        self.inputs = {item.name for item in self.model.get_inputs()}

    def encode(self, texts):
        np = self.np
        tokens = self.tokenizer.encode_batch(texts)
        fields = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
        arrays = {
            key: np.asarray([getattr(t, attr) for t in tokens], dtype=np.int64)
            for key, attr in fields.items()
            if key in self.inputs
        }
        vectors = self.model.run(None, arrays)[0]
        if vectors.ndim == 3:
            mask = arrays["attention_mask"][:, :, None].astype(np.float32)
            vectors = (vectors * mask).sum(axis=1) / mask.sum(axis=1).clip(min=1)
        if vectors.ndim != 2 or not np.isfinite(vectors).all():
            raise ValueError("无效句向量")
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True).clip(min=1e-8)


@IdleCache
def _load(path):
    try:
        return _Encoder(Path(path))
    except Exception as exc:
        logger.warning(f"[能力检索] 本地向量编码器不可用，保留词法和意图检索 {type(exc).__name__}")
        return None


def _build(ref, texts, encoder, background):
    # 两个索引段可独立更新。热更新替换索引后旧任务自动退出。
    try:
        matrix = None
        for offset in range(0, len(texts), _BATCH):
            if ref() is None:
                return
            batch = encoder.encode(texts[offset : offset + _BATCH])
            if matrix is None:
                matrix = encoder.np.empty((len(texts), batch.shape[1]), dtype=encoder.np.float32)
            matrix[offset : offset + len(batch)] = batch
        if (index := ref()) is not None:
            index.matrix = matrix
    except Exception as exc:
        logger.warning(f"[能力检索] 忽略未完成的向量索引 {type(exc).__name__}")
    finally:
        if background:
            _BUILD.release()


class DenseIndex:
    def __init__(self):
        self.texts = [] if os.environ.get("DRIFOX_CAPABILITY_ENCODER") else None
        self.matrix = None
        self.lock = threading.Lock()

    def ensure(self, encoder):
        with self.lock:
            if not self.texts:
                return
            background = len(self.texts) > 128
            if background and not _BUILD.acquire(blocking=False):
                return
            texts, self.texts = self.texts, None
        args = (weakref.ref(self), texts, encoder, background)
        if not background:
            _build(*args)
            return
        try:
            threading.Thread(target=_build, args=args, name="capability-embeddings", daemon=True).start()
        except RuntimeError:
            _BUILD.release()
            raise


def neighbors(query, segments):
    path = os.environ.get("DRIFOX_CAPABILITY_ENCODER")
    if not path or (encoder := _load(path)) is None:
        return {}
    try:
        vector = None
        matches = {}
        for segment in segments:
            index = segment.dense
            index.ensure(encoder)
            if index.matrix is None:
                continue
            if vector is None:
                vector = encoder.encode([query])[0]
            similarity = index.matrix @ vector
            top = min(32, len(similarity))
            for i in encoder.np.argpartition(-similarity, top - 1)[:top]:
                if similarity[i] >= 0.42:
                    matches[segment.keys[i]] = float(similarity[i])
        return matches
    except Exception as exc:
        logger.debug(f"[能力检索] 跳过本次句向量检索 {type(exc).__name__}")
        return {}

def local_sentence_vectors(path: str, texts: list[str]):
    """在本地编码短文本，返回归一化向量矩阵。缺少模型或可选依赖时返回 None。"""
    if not path or not texts or (encoder := _load(path)) is None:
        return None
    return encoder.encode(texts)
