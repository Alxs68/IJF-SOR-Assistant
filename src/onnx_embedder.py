"""Embedder denso ligero con onnxruntime + tokenizers, sin PyTorch (capa 2: Recuperacion Hibrida).

Reproduce el pipeline de sentence-transformers para all-MiniLM-L6-v2 (Transformer -> mean pooling -> L2) y ofrece la
misma interfaz que usan rre_engine y ood_detector: encode(textos, normalize_embeddings=...) y
get_sentence_embedding_dimension().

Solo lee archivos locales: nunca descarga nada. El modelo ONNX se busca en <snapshot>/onnx/model.onnx o en
<snapshot>/model.onnx. export_onnx() lo genera desde los pesos locales del snapshot; necesita torch, transformers y
onnx, pero solo en el momento de exportar.
"""

import json
import os
from typing import Iterable, List, Optional, Union

import numpy as np

ONNX_RELATIVE_PATHS = (os.path.join("onnx", "model.onnx"), "model.onnx")
ONNX_INPUT_NAMES = ("input_ids", "attention_mask", "token_type_ids")
DEFAULT_MAX_SEQ_LENGTH = 256


def find_onnx_model(model_dir: str) -> Optional[str]:
    """Ruta del modelo ONNX del snapshot, o None si no hay ninguno."""
    for rel in ONNX_RELATIVE_PATHS:
        path = os.path.join(model_dir, rel)
        if os.path.isfile(path):
            return path
    return None


def _read_json(path: str) -> dict:
    if not os.path.isfile(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _load_tokenizer(model_dir: str, max_seq_length: int):
    from tokenizers import Tokenizer
    from tokenizers.implementations import BertWordPieceTokenizer

    tokenizer_json = os.path.join(model_dir, "tokenizer.json")
    if os.path.isfile(tokenizer_json):
        tokenizer = Tokenizer.from_file(tokenizer_json)
    else:
        vocab = os.path.join(model_dir, "vocab.txt")
        if not os.path.isfile(vocab):
            raise FileNotFoundError(f"No hay tokenizer.json ni vocab.txt en {model_dir}")
        cfg = _read_json(os.path.join(model_dir, "tokenizer_config.json"))
        tokenizer = BertWordPieceTokenizer(
            vocab,
            clean_text=True,
            handle_chinese_chars=cfg.get("tokenize_chinese_chars", True),
            strip_accents=cfg.get("strip_accents"),
            lowercase=cfg.get("do_lower_case", True),
        )
    # Igual que sentence-transformers: truncado a max_seq_length (incluye [CLS]/[SEP]) y relleno al mas largo del lote.
    tokenizer.enable_truncation(max_length=max_seq_length)
    pad_id = tokenizer.token_to_id("[PAD]")
    tokenizer.enable_padding(pad_id=0 if pad_id is None else pad_id, pad_token="[PAD]")
    return tokenizer


class OnnxEmbedder:
    """Sustituto de SentenceTransformer para el modelo denso de RRE."""

    backend = "onnx"

    def __init__(self, model_dir: str, onnx_path: Optional[str] = None, intra_op_num_threads: Optional[int] = None):
        import onnxruntime as ort

        self.model_dir = model_dir
        self.onnx_path = onnx_path or find_onnx_model(model_dir)
        if not self.onnx_path:
            raise FileNotFoundError(f"No hay modelo ONNX en {model_dir} ({' ni '.join(ONNX_RELATIVE_PATHS)})")

        st_cfg = _read_json(os.path.join(model_dir, "sentence_bert_config.json"))
        self.max_seq_length = int(st_cfg.get("max_seq_length", DEFAULT_MAX_SEQ_LENGTH))
        pooling = _read_json(os.path.join(model_dir, "1_Pooling", "config.json"))
        if pooling and not pooling.get("pooling_mode_mean_tokens", False):
            raise ValueError(f"Pooling no soportado en {model_dir}: solo mean pooling")
        modules = _read_json(os.path.join(model_dir, "modules.json")) or []
        # Si el pipeline original termina en Normalize, sentence-transformers SIEMPRE normaliza.
        self.always_normalize = any(str(m.get("type", "")).endswith("Normalize") for m in modules)

        self.tokenizer = _load_tokenizer(model_dir, self.max_seq_length)
        options = ort.SessionOptions()
        if intra_op_num_threads:
            options.intra_op_num_threads = intra_op_num_threads
        self.session = ort.InferenceSession(self.onnx_path, sess_options=options, providers=["CPUExecutionProvider"])
        self.input_names = {i.name for i in self.session.get_inputs()}
        self.dimension = int(self.session.get_outputs()[0].shape[-1])

    def get_sentence_embedding_dimension(self) -> int:
        return self.dimension

    def _encode_batch(self, texts: List[str]) -> np.ndarray:
        encodings = self.tokenizer.encode_batch(texts)
        feeds = {
            "input_ids": np.array([e.ids for e in encodings], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in encodings], dtype=np.int64),
            "token_type_ids": np.array([e.type_ids for e in encodings], dtype=np.int64),
        }
        hidden = self.session.run(None, {k: v for k, v in feeds.items() if k in self.input_names})[0]
        mask = feeds["attention_mask"][..., None].astype(np.float32)
        summed = (hidden.astype(np.float32) * mask).sum(axis=1)
        return summed / np.clip(mask.sum(axis=1), 1e-9, None)

    def encode(self, sentences: Union[str, Iterable[str]], batch_size: int = 32,
               normalize_embeddings: bool = False, **_ignored) -> np.ndarray:
        """Como SentenceTransformer.encode: un texto devuelve un vector 1D; una lista, una matriz (n, dim)."""
        single = isinstance(sentences, str)
        texts = [sentences] if single else list(sentences)
        if not texts:
            return np.zeros((0, self.dimension), dtype=np.float32)
        out = np.concatenate([self._encode_batch(texts[i:i + batch_size]) for i in range(0, len(texts), batch_size)])
        if normalize_embeddings or self.always_normalize:
            out = out / np.clip(np.linalg.norm(out, axis=1, keepdims=True), 1e-12, None)
        out = out.astype(np.float32)
        return out[0] if single else out


def export_onnx(model_dir: str, output_path: str, opset: int = 14) -> str:
    """Exporta el Transformer del snapshot local a ONNX (salida: last_hidden_state). Uso offline, no en runtime."""
    import torch
    from transformers import AutoModel

    model = AutoModel.from_pretrained(model_dir, local_files_only=True)
    model.eval()
    sample = {name: torch.ones((1, 8), dtype=torch.long) for name in ONNX_INPUT_NAMES}
    sample["token_type_ids"] = torch.zeros((1, 8), dtype=torch.long)
    dynamic = {name: {0: "batch", 1: "sequence"} for name in ONNX_INPUT_NAMES}
    dynamic["last_hidden_state"] = {0: "batch", 1: "sequence"}
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with torch.no_grad():
        torch.onnx.export(
            model, (sample["input_ids"], sample["attention_mask"], sample["token_type_ids"]), output_path,
            input_names=list(ONNX_INPUT_NAMES), output_names=["last_hidden_state"],
            dynamic_axes=dynamic, opset_version=opset, do_constant_folding=True, dynamo=False,
        )
    return output_path
