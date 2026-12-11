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
