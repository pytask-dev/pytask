<div class="termy">

```console

$ pytask --log-cli --log-cli-level=INFO --show-capture=log
pytask <span class="termynal-dim">0.7.1 · my_project</span>                                         2 tasks

10:14:51 INFO     build:preparing report.txt
10:14:51 WARNING  build:publishing report is about to fail

<span class="termynal-dim">task_logging.py</span>
<span class="termynal-success">✓</span>  task_prepare_report                                              0.01s
<span class="termynal-failed">✗</span>  task_publish_report                                              0.01s

<span style="color: #bf2d2d">─────────── Task </span><span style="color: #6c1e1e; font-weight: bold">task_logging.py::</span><span style="color: #bf2d2d">task_publish_report</span><span style="color: #bf2d2d"> failed ───────────</span>

<span style="color: #f14c4c">╭──────────────────</span><span style="color: #f14c4c; font-weight: bold;"> Traceback </span><span style="color: #6c1e1e; font-weight: bold">(most recent call last)</span><span style="color: #f14c4c"> ──────────────────╮</span>
<span style="color: #cd3131">│</span>                                                                       <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span> <span style="color: #e5e510">...\git\my_project\task_logging.py</span>:<span style="color: #3b8eea">18</span> in <span style="color: #23d18b">task_publish_report</span>          <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span>                                                                       <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span>   15 │   logger.warning(<span style="color: #e5e510">"publishing report is about to fail"</span>)         <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span>   16 │   print(<span style="color: #e5e510">"stdout from publish"</span>)                                 <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span>   17 │   sys.stderr.write(<span style="color: #e5e510">"stderr from publish\n"</span>)                    <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span> <span style="color: #cd3131">❱ </span>18 │   <span style="color: #3b8eea">raise</span> <span style="color: #23d18b">RuntimeError</span>(<span style="color: #e5e510">"simulated publish failure"</span>)              <span style="color: #cd3131">│</span>
<span style="color: #cd3131">│</span>   19                                                                  <span style="color: #cd3131">│</span>
<span style="color: #cd3131">╰───────────────────────────────────────────────────────────────────────╯</span>
<span style="color: #f14c4c; font-weight: bold;">RuntimeError:</span> simulated publish failure

─────────────────────── Captured log during call ────────────────────────
10:14:51 WARNING  build:publishing report is about to fail
```

</div>
