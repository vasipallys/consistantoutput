# Example requirement

Add a `RateLimiter` utility to this project:

- A `TokenBucketRateLimiter` class with `capacity` and `refill_rate_per_s`
  constructor arguments.
- An `allow(key: str) -> bool` method that returns whether the caller
  identified by `key` may proceed, refilling tokens based on elapsed time.
- Thread-safe. Pure standard library (no external dependencies).
- Include docstrings and type hints matching the existing code style.

Run it:

```
python -m codegen_agent.cli --requirement-file examples/example_requirement.md --workspace .
```
