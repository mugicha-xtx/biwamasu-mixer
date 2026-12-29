# セキュリティポリシー / Security Policy

## 対象範囲 / Supported Versions

`main` ブランチ上の最新コード（`firmware/`・`web/index.html`・`scripts/`）のみを対象とします。  
Only the latest `main` branch (`firmware/`, `web/index.html`, and `scripts/`) is supported.

## 脆弱性の報告方法 / Reporting a Vulnerability

WebUI（WebHID / WebUSB・CSP・XSS 等）やファームウェア・スクリプトに**悪用可能なセキュリティ上の脆弱性**を見つけた場合は、公開 Issue には投稿せず、GitHub の非公開報告機能（[**Report a vulnerability**](https://github.com/mugicha-xtx/biwamasu-mixer/security/advisories/new)）からご連絡ください。

- 本プロジェクトは個人の非営利 DIY プロジェクト（MIT License・無保証）であり、報奨金（Bug Bounty）や対応期限（SLA）のお約束はありませんが、確認できた問題にはベストエフォートで対処します。
- **「音が出ない」「認識しない」「配線の仕方がわからない」といった組み立て・設定トラブルはセキュリティ報告の対象外です**（個別サポートは行っていません。[README.md](README.md) を参照してください）。

---

If you discover an **exploitable security vulnerability** in the WebUI (WebHID / WebUSB, CSP, XSS, etc.), firmware, or scripts, please **do not open a public issue**. Instead, submit it privately via GitHub Security Advisories ([**Report a vulnerability**](https://github.com/mugicha-xtx/biwamasu-mixer/security/advisories/new)).

- This is a personal, non-commercial DIY project provided "AS IS" under the MIT License without a bug bounty program or response SLA; confirmed security issues are addressed on a best-effort basis.
- General assembly, wiring, or audio setup questions are **not** security reports (no 1-on-1 troubleshooting is provided; see [README.md](README.md)).
