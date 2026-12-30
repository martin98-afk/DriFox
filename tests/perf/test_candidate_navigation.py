"""真实 Servo 设置页，计入布局后再读取耗时。"""

from statistics import median

import pytest

from tests.widgets.test_provider_model_interactions import model_list  # noqa: F401


@pytest.mark.perf
def test_candidate_first_open(model_list):  # noqa: F811
    js = model_list
    js("""
        window.choices = Array.from({length:4000}, (_,i) => ({
            name:'gateway/model-'+i, reason:'本次未启用'
        }));
        window.headButton = document.querySelector('.models-cand-head');
        window.candidateArea = document.querySelector('.models-cand-body');
    """)
    samples = []
    for _ in range(7):
        elapsed, count, first, height = js("""(() => {
            if (headButton.getAttribute('aria-expanded') === 'true') headButton.click();
            __setModels([], choices);
            void document.body.offsetHeight;
            const start = performance.now();
            headButton.click();
            const height = candidateArea.offsetHeight;
            return [performance.now() - start, candidateArea.children.length,
                candidateArea.firstElementChild.textContent, height];
        })()""")
        assert height > 0 and first == "gateway/model-0"
        samples.append(elapsed)
    print(f"4000 个候选，展开含布局中位 {median(samples):.2f} ms，最大 {max(samples):.2f} ms，挂载 {count} 项")
