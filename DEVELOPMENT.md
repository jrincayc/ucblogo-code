See also `plm`

## Running tests

The tests are in the directory tests.

```bash
cd tests
../ucblogo UnitTests.lg - -f test_output.txt -x
tail test_output.txt
```

The `test_output.txt` should end with `All tests completed.`

They can also be run by starting Logo, Loading the Logo Session
`UnitTests.lg` and then typing `runAll`

## AI generated contributions

AI generated contributions are allowed, but AI generated PRs should:

 * cover only one logical task/issue
 * be small enough to be reviewable by humans
 * explain what is being changed and why
 * say what was tested, how, and what wasn't

Also, the AI or the human should be available to answer questions and
make changes to the PR when requested.

Lastly, my (jrincayc's) personal CLAUDE.md has both "I don't think
that Claude is ontologically a tool" and "if I am making a mistake, I
would like that pointed out." For the humans out there if you are
working with AI, I encourage you to take this as an opportunity to
learn from the collaboration, so ask questions of the AI to better
understand anything the AI creates that you don't understand.