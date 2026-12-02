# MacBERT 预览版离线规则

此目录包含 `0.1.4-pre.2` 预览包中规则组件的冻结源码。Electron 的原生 ONNX Runtime 完成推理，组件通过本机管道与桌面引擎传递文本区间。[规则许可](LICENSE) · [词表归属](legal_redactor/lexicon/NOTICE.txt)

在目标平台使用 Python 3.12 构建规则程序，再从预览包提取 `resources/macbert` 模型目录。

```sh
python -m pip install pyinstaller==6.17.0 pypinyin==0.55.0
python scripts/build-macbert-rules.py macbert-build
```

开发模式将 `REDACTOR_ONNX_DIR` 指向模型目录，将 `REDACTOR_MACBERT_RULES` 指向 `macbert-build/macbert-rules` 内的规则可执行文件。构建便携包时，将模型目录和规则组件目录分别传给 `stage-portable.py` 的 `--model` 和 `--rules`。桌面运行仍使用预览包自带的原生模型和规则组件。
