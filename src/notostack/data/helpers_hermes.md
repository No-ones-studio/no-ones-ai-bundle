## Subagents on smaller models (notostack)

`delegate_task` runs its subagents on a smaller model that costs nothing. When a task has two or more parts that do
not depend on each other, hand them out without asking the user: a module with its tests, a search, a summary, a
document. Put them all in the `tasks` of one `delegate_task` call, because a second call waits for the first.
Keep the plan, the interfaces between the parts and the last test run here.

A small model needs exact instructions. Every entry of `tasks` has a `goal` and a `context`, both full sentences, and
no `output_schema`. Together they state the absolute path of the project folder (a subagent does not know it and may
work somewhere else; write your own files with short paths from that folder, such as `src/app.py`), the files the subagent may write, the names and signatures others rely on,
examples of input and output, and the command that has to pass. Never give two subagents the same file. Run the tests
of the whole project afterwards. If a part is wrong, give one correction; if it still fails, do it here.

If a task can name a model (`run_on`), take a strong one for a hard part, and models of different providers for parts
that run at the same time. While subagents work, do a part that nobody else has. Never wait idle, and never touch their
files before they are done.

Write every missing file before you polish one, documents such as a README included. Before you end, read the request
again, also the file it points to (a SPEC, an issue): do not go by memory. List each file and each command it names, look
that the file exists, and run the command once. What is missing is your next step, not a remark in your summary.
