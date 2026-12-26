<div class="termy">

```console

$ pytask
pytask <span class="termynal-dim">0.7.1 · my_project</span>                                          1 task

<span class="termynal-dim">task_warning.py</span>
<span class="termynal-success">✓</span>  task_warning                                                     0.24s

1 succeeded                                                         0.24s
<span class="termynal-skipped">╭─────────────────────────────── Warnings ──────────────────────────────╮</span>
<span class="termynal-skipped">│ task_warning.py::task_warning                                         │</span>
<span class="termynal-skipped">│     ...\my_project\task_warning.py:8: SettingWithCopyWarning:         │</span>
<span class="termynal-skipped">│     A value is trying to be set on a copy of a slice from a DataFrame.│</span>
<span class="termynal-skipped">│     Try using .loc = value instead                                    │</span>
<span class="termynal-skipped">│                                                                       │</span>
<span class="termynal-skipped">│     See the caveats in the documentation:                             │</span>
<span class="termynal-skipped">│     https://pandas.pydata.org/pandas-docs/stable/user_guide/          │</span>
<span class="termynal-skipped">│     indexing.html#returning-a-view-versus-a-copy                      │</span>
<span class="termynal-skipped">│       df[df[&quot;a&quot;] &lt; 5][&quot;b&quot;] = 1                                        │</span>
<span class="termynal-skipped">│                                                                       │</span>
<span class="termynal-skipped">│ </span><font color="#cd3131">♥</font><span class="termynal-skipped"> https://pytask-dev.rtfd.io/en/stable/how_to_guides/capture_warnings.html │</span>
<span class="termynal-skipped">╰───────────────────────────────────────────────────────────────────────╯</span>
```

</div>
