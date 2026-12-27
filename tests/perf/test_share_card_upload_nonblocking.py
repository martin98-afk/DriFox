from pathlib import Path


def test_html_deploy_does_not_block_ui():
    source = Path("plugins/qt_frontend/widgets/cards/floating/share_card.py").read_text("utf8")
    assert "class _EdgeOneDeployThread(QThread)" in source
    assert "worker.start()" in source
    assert "self._upload_btn.setEnabled(False)" in source
