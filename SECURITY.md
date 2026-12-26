# Security

Please do not open a public issue for a security problem. On GitHub, open the [Security tab](https://github.com/flamfoof/modelogue/security) and choose **Report a vulnerability**. Only the maintainer can see it.

Include the version, your system, the steps to reproduce it, and what someone could do with it. Leave out real messages, passwords and keys.

One person maintains Modelogue, so replies can take several days. Fixes go into the latest release only.

[Privacy and safety](README.md#privacy-and-safety) explains what Modelogue does and does not protect. Two limits are known and are not vulnerabilities: names are not verified, and any program running under your account can read the board.

## Fixed problems

- **Before 0.15.2, a message could make Claude Code read your files.** Claude Code attaches the file named after an `@` in its input, even with `--tools ""`. A message with such a path, handled by `wake --reply`, could send the file's contents back to the sender. In `converse`, the contents could end up in the discussion. Update if you use either one with Claude Code.
