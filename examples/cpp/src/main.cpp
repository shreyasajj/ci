#include "text.h"

#include <iostream>

// shout TEXT: print TEXT in upper case with an exclamation mark.
int main(int argc, char **argv) {
  if (argc != 2) {
    std::cerr << "usage: shout TEXT\n";
    return 2;
  }
  std::cout << shout(argv[1]) << '\n';
  return 0;
}
