# setup.py
from setuptools import setup, find_packages
import os


def read_long_description():
    here = os.path.abspath(os.path.dirname(__file__))
    readme_path = os.path.join(here, "README.md")
    if os.path.exists(readme_path):
        with open(readme_path, "r", encoding="utf-8") as fh:
            return fh.read()
    return (
        "NithinLang V3.0 — Neuro-Symbolic Verified Compiler: Multi-Lingual, "
        "Z3 Formal Verification, Self-Healing, C99/ESP32 & WebAssembly Codegen."
    )


setup(
    name="nithinlang",
    version="3.1.0",
    author="Veera Nithin (NGI Empire)",
    author_email="nithinlang@opensource.dev",
    license="Apache-2.0",
    description=(
        "NithinLang V3.0: Neuro-Symbolic Verified Compiler — Multi-Lingual, "
        "Z3 Formal Verification, Self-Healing, C99/ESP32 & WebAssembly Codegen."
    ),
    long_description=read_long_description(),
    long_description_content_type="text/markdown",
    url="https://github.com/VeeraNithin/NithinLang",
    package_dir={"": "src"},
    packages=find_packages(where="src"),
    package_data={
        "nithinlang": [
            "dicts/*.json",
        ],
    },
    include_package_data=True,
    python_requires=">=3.9",
    install_requires=[
        "z3-solver>=4.12.0",
        "click>=8.1.0",
        "rich>=13.0.0",
        "requests>=2.31.0",
    ],
    extras_require={
        "jit": ["llvmlite>=0.41.0"],
        "ml": ["numpy>=1.24.0", "pandas>=2.0.0", "scikit-learn>=1.3.0"],
        "game": ["pygame-ce>=2.5.0"],
        "ai": ["llama-cpp-python>=0.2.0", "ollama>=0.1.0"],
        "dev": [
            "pytest>=7.4.0",
            "black>=23.0.0",
            "mypy>=1.5.0",
            "flake8>=6.0.0",
        ],
        "all": [
            "llvmlite>=0.41.0",
            "numpy>=1.24.0",
            "pandas>=2.0.0",
            "scikit-learn>=1.3.0",
            "pygame-ce>=2.5.0",
            "llama-cpp-python>=0.2.0",
            "ollama>=0.1.0",
        ],
    },
    entry_points={
        "console_scripts": [
            "nithin=nithinlang.cli:main",
        ],
    },
    classifiers=[
        "Development Status :: 4 - Beta",
        "Environment :: Console",
        "Intended Audience :: Developers",
        "Intended Audience :: Science/Research",
        "License :: OSI Approved :: Apache Software License",
        "Operating System :: OS Independent",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.9",
        "Programming Language :: Python :: 3.10",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Topic :: Software Development :: Compilers",
        "Topic :: Software Development :: Interpreters",
        "Topic :: Scientific/Engineering :: Artificial Intelligence",
    ],
    zip_safe=False,
)
