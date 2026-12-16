# Good first issues

## Make queue aging visible in explain

Add the remaining time until a waiting job blocks further backfill. Cover
a fresh entry, an aged entry and strict FIFO with deterministic tests. Keep
the state file unchanged.

## Add a CI recipe for mixed worker sizes

Write a short example with a small test process and a larger build process
sharing one directory. Show how to handle exit code 2 and how to inspect a
temporary queue. Use only synthetic commands.

## Add a high-page-size fixture

Exercise the macOS parser with another realistic page size and whitespace
variation. Verify byte conversion and keep the fixture free of host identifiers.
