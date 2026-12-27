# 开发者自签名（Windows Authenticode）

当前发布 exe 已附加一个**自签名开发者证书**的 Authenticode 签名，不购买 CA 证书，
也不把证书安装为受信任根：

- 文件：`dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe`
- 签名类型：Authenticode + SHA-256
- Subject / Issuer：`CN=赵水六`（长期个人发布者身份，不带产品名）
- 证书指纹：`859E6E00156882E3471BF36B6D2B94190B80148E`
- 有效期：2026-12-27 13:15:36 至 2031-12-27 13:25:36
- 公开证书：`packaging\noodle_stretcher_developer_self_signed.cer`

这是自签证书，**没有时间戳，也没有公共 CA 信任链**。`Get-AuthenticodeSignature` 会显示
`Status=UnknownError`（“在不受信任的根证书中终止”），但 `SignatureType=Authenticode` 且
能读出上面的 SignerCertificate。它不会消除 SmartScreen/UAC 的未知发布者警告。

私钥只保存在本机 `Cert:\CurrentUser\My`（Thumbprint 同上），并另做了带密码的备份：
`F:\DSH\backupfiles\V1_developer_signature_zhaoshuiliu_20261227\`（PFX + 密码文件）。不要把 PFX 或密码
放进仓库/发布压缩包；`.gitignore` 已排除 `*.pfx`、`*.p12`、`*.key`。

## 重新签名（重建 exe 后必须做）

PyInstaller 重建会抹掉签名；签完也不要再改动 exe。桌面上只签我们自己的主 exe，
不要签 `_internal` 里的 Qt/FFmpeg 等第三方文件。

```powershell
$cert = Get-Item 'Cert:\CurrentUser\My\859E6E00156882E3471BF36B6D2B94190B80148E'
Set-AuthenticodeSignature -FilePath '.\dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe' `
  -Certificate $cert -HashAlgorithm SHA256
```

若证书不在本机，用备份 PFX 和密码导入 `Cert:\CurrentUser\My` 后再签。换一台机器/重装后
不要把旧签名说成有可信发布者；它始终是自签。
