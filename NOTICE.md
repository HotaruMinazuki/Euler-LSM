# Euler-LSM · 署名与引用

Copyright © 2026–2027 [HotaruMinazuki](https://github.com/HotaruMinazuki)

引用本项目的代码、Lean 形式化或实验数据时，请保留项目署名 **HotaruMinazuki**，并注明使用的版本。引用 v10.1 可使用以下格式或下载 [CITATION.cff](CITATION.cff)。

> HotaruMinazuki. (2027). [*Euler-LSM* (v10.1)](https://github.com/HotaruMinazuki/Euler-LSM/tree/v10.1) [Computer software]. GitHub.

## 版本核对

附注标签 [`v10.1`](https://github.com/HotaruMinazuki/Euler-LSM/tree/v10.1) 标记这份研究快照。[实验报告](Euler-LSM-V10.1.md)记录的是 2026 年 12 月的测量，引用年份对应署名快照的发布年份。

[SHA-256 清单](v10.1.sha256)列出了快照中除清单自身以外的全部文件，按 Git 保存的原始字节计算。可在 Git Bash 或带有 `sha256sum` 的终端中运行以下命令，下载单独的副本并校验。

```sh
git clone --branch v10.1 --depth 1 https://github.com/HotaruMinazuki/Euler-LSM.git Euler-LSM-v10.1
cd Euler-LSM-v10.1
git tag -l v10.1 --format="%(contents)"
sha256sum v10.1.sha256
sha256sum --check --quiet v10.1.sha256
```

将清单的摘要与标签注释中的 SHA-256 比对。最后一条命令会报告文件缺失或内容不符的情况。

## 署名范围

本声明记录项目的公开署名和版本，未授予开源许可。第三方成果沿用各自的署名与许可。引用相关算法、工具或论文时，请同时注明原始来源。

Please credit **HotaruMinazuki** and cite the version used. This notice grants no open-source license. Third-party works retain their own attribution and licenses.
