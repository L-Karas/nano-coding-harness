"""工具输出解码：一份输出里 shell 内建的 UTF-8 与子进程的本机代码页要各解各的。"""
import core.tools.utils as utils

# 真实命令 `echo 检查结果如下 && python -c "print('中文结果：零宽探针')"` 经 git-bash 的原始输出
_MIXED_OUTPUT = (
    b"\xe6\xa3\x80\xe6\x9f\xa5\xe7\xbb\x93\xe6\x9e\x9c\xe5\xa6\x82\xe4\xb8\x8b\n"
    b"\xd6\xd0\xce\xc4\xbd\xe1\xb9\xfb\xa3\xba\xc1\xe3\xbf\xed\xcc\xbd\xd5\xeb\r\n"
)


def test_to_text_decodes_mixed_utf8_and_gbk_per_line(monkeypatch):
    """整块二选一会让 GBK 段全成 U+FFFD；逐行回退后两段都要正确。"""
    monkeypatch.setattr(utils.locale, "getpreferredencoding", lambda *args, **kwargs: "cp936")

    assert utils._to_text(_MIXED_OUTPUT) == "检查结果如下\n中文结果：零宽探针\r\n"


def test_to_text_keeps_pure_gbk_output(monkeypatch):
    """纯本机代码页输出（单条 python 命令）行为不变。"""
    monkeypatch.setattr(utils.locale, "getpreferredencoding", lambda *args, **kwargs: "cp936")

    assert utils._to_text("零宽探针：中文\n".encode("gbk")) == "零宽探针：中文\n"
