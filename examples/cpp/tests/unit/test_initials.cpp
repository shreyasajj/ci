#include "text.h"

#include <iostream>

int main() {
  const std::string got = initials("ada king lovelace");
  if (got != "AKL") {
    std::cerr << "initials: expected AKL, got " << got << '\n';
    return 1;
  }
  return 0;
}
