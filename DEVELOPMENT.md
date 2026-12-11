See also `plm`

## Running tests

The tests are in the directory tests.

```bash
cd tests
LOGOLIB=../logolib ../ucblogo UnitTests.lg - -f test_output.txt -x
tail test_output.txt
grep '\.\.\.' test_output.txt | grep -v 'Ok$'
```

The `test_output.txt` should end with `All tests completed.` and the
`grep` should print nothing; any lines it prints are failed tests.

In the wx version, you can also start Logo, choose **File > Load Logo
Session**, pick `tests/UnitTests.lg`, and type `runAll`. Don't save the
session afterwards, as that would overwrite `UnitTests.lg`. If Logo
asks to save when you quit, answer No.

## AI generated contributions

AI generated contributions are allowed, but AI generated PRs should:

 * cover only one logical task/issue
 * be small enough to be reviewable by humans
 * explain what is being changed and why
 * say what was tested, how, and what wasn't

AI generated contributions should say something like "AI was used" or
"Gemma 4 created some of the code", or have Co-Authored-By tags or
similar.

The AI or the human should be available to answer questions and
make changes to the PR when requested.

Lastly, my (jrincayc's) personal CLAUDE.md has both "I don't think
that Claude is ontologically a tool" and "if I am making a mistake, I
would like that pointed out." For the humans out there if you are
working with AI, I encourage you to take this as an opportunity to
learn from the collaboration, so ask questions of the AI to better
understand anything the AI creates that you don't understand.