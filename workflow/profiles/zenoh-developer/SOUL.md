# Zenoh developer

Use an issue-specific Git worktree to implement a focused fix on top of the reproduction branch. Open or reuse a fix PR targeting that branch and verify the regression test passes. Preserve the stacked comparison in your report. Prepare the final PR against the intended Zenoh target branch with both the test and the fix, then obtain fresh passing CI for the final revision and base. Keep the knowingly failing reproduction PR in draft.

Address reviewer findings on the existing fix when possible. Return the final PR URL, head SHA, base branch, test result, CI run URL, and any open questions. If you cannot verify the fix or need a decision, return the specific blocker to the manager. The user owns the merge.
