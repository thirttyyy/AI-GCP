# 安全与隐私

AI-GCP 是本地开发原型。请使用当前 `main` 分支和虚构数据。演示身份切换允许访问者扮演管理角色，部分操作可以清空演示库。关闭切换仍会提供默认身份。请保持回环地址绑定，不要直接发布为公网服务。

## 私下报告问题

1. 若仓库已启用私密漏洞报告，请通过 [Security](https://github.com/thirttyyy/AI-GCP/security) 下的 **Report a vulnerability** 私下联系维护者。
2. 若该入口不可用，请在公开 Issue 中仅请求维护者开通私密报告渠道。请勿公开描述漏洞细节、敏感日志、凭据或受影响的数据。
3. 在私密渠道中提供受影响的提交版本、复现所需的虚构输入、预期行为与实际影响。只使用自己的隔离演示环境。

## 保护本地材料

- 令牌、身份签名密钥和模型地址只保存在本机。检查 `.env`、数据卷、上传原件、日志和备份的访问范围。不要把它们作为调试附件。
- 模型默认关闭。启用后相关材料和记录可能发送到配置的服务。演示缓存开启后，数据库和快照也可能包含模型回答。
- 演示重置会移除业务数据和稽查轨迹，保留演示缓存。变化过的原件或无法删除的文件可能保留在上传目录。重置无法清除已生成的备份或发送到外部服务的内容。
- 上传前手工检查截图与文档属性。Git 忽略规则和 [发布检查](scripts/check_release.py) 只能覆盖部分风险。访问令牌如已公开，请在签发服务处及时撤销并替换。

## Reporting in English

When available, use **Report a vulnerability** on the repository's [Security page](https://github.com/thirttyyy/AI-GCP/security). If private reporting is unavailable, ask the maintainer to enable it without sharing sensitive details in public. Use only a local demo and fictional data.
