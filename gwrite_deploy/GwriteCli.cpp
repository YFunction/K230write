#include "../include/hanzi.h"

#include <filesystem>
#include <iostream>
#include <string>

int main(int argc, char** argv) {
    if (argc != 11) {
        std::cerr << "usage: gwrite-gcode TEXT OUTPUT RATE X0 Y0 Z_UP Z_DOWN COLS ROWS SIZE\n";
        return 2;
    }

    try {
        const std::string text = argv[1];
        const std::string output = argv[2];
        const double rate = std::stod(argv[3]);
        const double x0 = std::stod(argv[4]);
        const double y0 = std::stod(argv[5]);
        const double zUp = std::stod(argv[6]);
        const double zDown = std::stod(argv[7]);
        const int columns = std::stoi(argv[8]);
        const int rows = std::stoi(argv[9]);
        const double size = std::stod(argv[10]);

        if (text.empty() || columns < 1 || rows < 1 || size <= 0.0 || rate <= 0.0) {
            std::cerr << "invalid generation parameters\n";
            return 2;
        }

        // This target intentionally links only the G-code generator core.
        // It does not link DexArmController and cannot open UART2 or move the arm.
        hanzi generator(1);
        generator.printGCode(text, rate, x0, y0, zUp, zDown,
                             columns, rows, size, true, output);

        const std::filesystem::path outputPath = std::filesystem::u8path(output);
        if (!std::filesystem::exists(outputPath) ||
            std::filesystem::file_size(outputPath) == 0) {
            std::cerr << "G-code output was not created\n";
            return 1;
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "generation failed: " << error.what() << '\n';
        return 1;
    }
}
