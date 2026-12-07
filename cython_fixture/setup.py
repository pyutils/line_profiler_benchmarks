from setuptools import setup, Extension
from Cython.Build import cythonize
setup(ext_modules=cythonize([
    Extension('lpbench_cython.kernels', ['lpbench_cython/kernels.pyx'],
              define_macros=[('CYTHON_TRACE', '1')])],
    compiler_directives={'language_level': 3, 'linetrace': True, 'profile': True}))
