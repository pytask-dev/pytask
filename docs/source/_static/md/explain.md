<div class="termy">

```console

$ pytask --explain
pytask <span class="termynal-dim">0.7.1 · my_project</span>                                         3 tasks

<span class="termynal-dim">task_data.py</span>
<span class="termynal-dim">&gt;</span>     task_create_data                                              0.01s

<span class="termynal-dim">task_analysis.py</span>
<span class="termynal-dim">&gt;</span>     task_analyze                                                  0.01s

<span style="color: var(--termynal-blue); font-weight: bold;">────────────────────────────── Explanation ──────────────────────────────</span>

<span class="termynal-success">─── Tasks that would be executed ────────────────────────────────────────</span>

<span style="font-weight: bold;">task_data.py::task_create_data</span>
  • task_data.py::task_create_data: Changed

<span style="font-weight: bold;">task_analysis.py::task_analyze</span>
  • Preceding task_data.py::task_create_data would be executed

<span class="termynal-skipped">─── Skipped tasks ───────────────────────────────────────────────────────</span>

<span style="font-weight: bold;">task_plot.py::task_plot</span>
  • Skipped by marker

1 skipped · 2 would run                                             0.02s
```

</div>
