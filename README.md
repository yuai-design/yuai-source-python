# `yuai-source-python`

Zero-dependency Python source runtime (`ctypes` FFI bindings to `libyuai`) and typed `ContractSpec` codegen (`yuai-codegen-python`) for [Yuai](https://github.com/yuai-design/yuai).

## Codegen

```bash
yuai spec ./Main.yuai | python3 -m yuai_source.codegen > contracts.py
```

## Running Tests

```bash
YUAI_LIB_PATH=../yuai/target/debug/libyuai.dylib python3 -m unittest discover -s tests -v
```
