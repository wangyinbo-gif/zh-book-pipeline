# 模型来源与许可（MODELS）

本仓在 OCR/竖排路线里用到两类 ONNX 模型：一类随仓分发，一类由依赖包自带。两类都靠
**SHA-256 作为唯一版本锚**——上游没有给出按文件的版本号，哈希一致即同一文件。

复核命令（缺文件或哈希不符会非 0 退出）：

```bash
python tools/e2e_check.py --verify-models
```

## 1. 随仓分发

| 文件 | 大小 | SHA-256 | 上游 | 转换 | 许可 | 许可全文 |
| --- | --- | --- | --- | --- | --- | --- |
| `models/ch_PP-OCRv5_rec_mobile.onnx` | 16,631,306 B | `5825fc7ebf84ae7a412be049820b4d86d77620f204a041697b0494669b1742c5` | PaddleOCR PP-OCRv5 系列（<https://github.com/PaddlePaddle/PaddleOCR>）rec mobile | 无（官方导出权重原样入库，未量化/裁剪/改名） | Apache-2.0 | `models/LICENSE-APACHE-2.0.txt` |

用途：竖排（右起竖排扫描件）路线专用——页图先做字形直立横拼，再送这个**横排识别器**（rec-only，不含检测）。

## 2. 依赖自带（不随仓）

| 文件 | SHA-256 | 来源包 | 许可 |
| --- | --- | --- | --- |
| `ch_PP-OCRv4_det_infer.onnx` | `d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9` | `rapidocr-onnxruntime`（1.4.4 及同系列） | Apache-2.0（PaddleOCR 导出权重，随包分发） |
| `ch_PP-OCRv4_rec_infer.onnx` | `48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b` | 同上 | 同上 |
| `ch_ppocr_mobile_v2.0_cls_infer.onnx` | `e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c` | 同上（方向分类 cls） | 同上 |

三个文件的哈希记在 `tools/models/MODELS.sha256`，与随仓模型用同一份清单复核；路径按 basename
在 `models/`、`tools/models/` 与 site-packages 里搜索，所以换环境（venv / 系统 Python）也能核。

## 3. 明确未入库

- PP-OCRv5 **server** 版（约 84 MB）：单栏识别耗时不可接受，未采用；
- Tesseract `chi_tra_vert`（12.9 MB）：只做过交叉校验（CER 15.9–16.6%），不进主线，也不入库。

## 4. 归属与再分发

- 两个上游权重均为 PaddleOCR 发布物，Apache-2.0；随仓副本保留原始权重文件，未修改，故不需要额外的
  "modified files" 声明；Apache-2.0 第 4 条要求的许可证副本即 `models/LICENSE-APACHE-2.0.txt`。
- 本仓自身代码许可见仓库根 `LICENSE`；模型许可与代码许可彼此独立，不互相覆盖。
