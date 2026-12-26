<div class="termy">

```console

$ pytask
pytask <span class="termynal-dim">0.7.1 · my_project</span>                                         2 tasks

<span class="termynal-dim">task_capture.py</span>
<span class="termynal-success">✓</span>  task_func1                                                       0.01s
<span class="termynal-failed">✗</span>  task_func2                                                       0.01s

<span style="color: #bf2d2d">──────────────── Task </span><span style="color: #6c1e1e; font-weight: bold">task_capture.py::</span><span style="color: #bf2d2d">task_func2</span><span style="color: #bf2d2d"> failed ────────────────</span>

<span style="color: #f14c4c">╭───────────────────</span><span style="color: #f14c4c; font-weight: bold;"> Traceback </span><span style="color: #6c1e1e; font-weight: bold">(most recent call last)</span><span style="color: #f14c4c"> ─────────────────╮</span>
<span style="color: #cd3131">│</span>                                                                       <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span> <span style="color: #e5e510">...\git\pytask-examples\task_capture.py</span>:<span style="color: #3b8eea">13</span> in <span style="color: #23d18b">task_func2</span>              <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span>                                                                       <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span>   10                                                                  <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span>   11 <span style="color: #3b8eea">def</span> <span style="color: #23d18b">task_func2</span>():                                                <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span>   12 │   <span style="color: #29b8db">print</span>(<span style="color: #e5e510">&quot;Debug statement&quot;</span>)                                     <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span> <span style="color: #cd3131">❱ </span>13 │   <span style="color: #3b8eea">assert</span> <span style="color: #3b8eea">False</span>                                                 <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span>   14                                                                  <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span>   15                                                                  <span style="color: #cd3131">│</span>
<span style="color: #cd3131">╰───────────────────────────────────────────────────────────────────────╯</span>
<span style="color: #f14c4c; font-weight: bold;">AssertionError</span>

────────────────────── Captured stdout during call ──────────────────────
Debug Statement

1 failed · 1 succeeded                                              0.03s
```

</div>
