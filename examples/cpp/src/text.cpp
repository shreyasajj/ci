#include "text.h"

#include <cctype>
#include <sstream>

std::string initials(const std::string &name) {
  std::istringstream words(name);
  std::string word;
  std::string letters;
  while (words >> word) {
    letters += static_cast<char>(std::toupper(static_cast<unsigned char>(word[0])));
  }
  return letters;
}

std::string shout(const std::string &text) {
  const auto first = text.find_first_not_of(' ');
  const auto last = text.find_last_not_of(' ');
  std::string loud = text.substr(first, last - first + 1);
  for (char &c : loud) {
    c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  }
  return loud + "!";
}
