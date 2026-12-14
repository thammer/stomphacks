# Contributing to Stomphacks

Pull requests are welcome. These four things make them easy to review and
merge.

## 1. Small and on their own

One fix or one feature per pull request, against the current main. Two
unrelated fixes are two pull requests.

## 2. Say what you tested

Write down what you ran and where: which pedal, which firmware, which
operating system. "Not run on a pedal" is a fine answer, as long as it is
said.

A change to anything under `tools-pedal/` needs a run on a real pedal before
it is merged. Those tools are what stand between a user and a bricked pedal,
so I review them extra carefully.

## 3. License, and where the code comes from

Everything here is MIT licensed. By opening a pull request you agree that your
change is released under the same license.

Only send code you have the right to send: nothing copied or translated from
Zoom's effect files or firmware (disassemblies included), and nothing from GPL
projects. The full policy is in
[docs/ip-and-licensing.md](docs/ip-and-licensing.md).

## 4. AI-assisted pull requests

Code written with an AI assistant is welcome on the same terms as any other.
A person sends it and answers for it: you understand the change, answer the
review questions and fix what comes up.

Saying that an assistant helped is appreciated, and a co-author line for it
stays in the history. For a large change, also say where the ideas came from:
an assistant may have read code that cannot be copied here, and point 3 still
applies.
