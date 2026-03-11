from setuptools import setup, find_packages

setup(
    name="shadowgate",
    version="0.1.0",
    packages=find_packages(exclude=["tests*"]),
    install_requires=["fastapi>=0.109.0", "httpx>=0.27.0", "uvicorn[standard]>=0.27.0"],
    entry_points={"console_scripts": ["shadowgate=shadowgate.cli:main"]},
    python_requires=">=3.10",
)
