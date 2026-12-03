"""Lane worktrees: sweep the finished ones, list the ones that still hold work.

* :mod:`src.worktrees.contract`: fleet-config's sweep and safe remover, loaded
  from its checkout. The classes, and every removal, are fleet-config's;
* :mod:`src.worktrees.facts`: what one leftover holds, and the mark that tells
  whether it has changed since;
* :mod:`src.worktrees.service`: the passes, the owner's Keep and Remove, and
  the section the Board shows.
"""
