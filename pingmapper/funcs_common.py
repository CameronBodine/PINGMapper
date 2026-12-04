# Part of PING-Mapper software
#
# GitHub: https://github.com/CameronBodine/PINGMapper
# Website: https://cameronbodine.github.io/PINGMapper/ 
#
# Co-Developed by Cameron S. Bodine and Dr. Daniel Buscombe
#
# Inspired by PyHum: https://github.com/dbuscombe-usgs/PyHum
#
# MIT License
#
# Copyright (c) 2025 Cameron S. Bodine
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

import os, sys, struct, gc, io, contextlib

# Configure TensorFlow runtime defaults as early as possible so informational
# startup messages do not leak to stderr before logging is initialized.
os.environ.setdefault('TF_CPP_MIN_LOG_LEVEL', '3')
os.environ.setdefault('TF_ENABLE_ONEDNN_OPTS', '0')
os.environ.setdefault('AUTOGRAPH_VERBOSITY', '0')

# Add 'pingmapper' to the path, may not need after pypi package...
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PACKAGE_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.append(PACKAGE_DIR)

from joblib import Parallel, delayed, cpu_count
from glob import glob
import requests, zipfile

################################################################################
import warnings
warnings.simplefilter("ignore")
################################################################################

import numpy as np
from array import array as arr

from osgeo import gdal
import pyproj

if 'GDAL_DATA' not in os.environ:
    prefix = os.environ.get('CONDA_PREFIX', os.path.dirname(os.path.dirname(sys.executable)))
    candidates = [
        os.path.join(prefix, 'share', 'gdal'),            # conda/pixi on Linux/macOS
        os.path.join(prefix, 'Library', 'share', 'gdal'),  # conda/pixi on Windows
    ]
    for _candidate in candidates:
        if os.path.isdir(_candidate):
            os.environ['GDAL_DATA'] = _candidate
            break

import rasterio
import geopandas as gpd
from rasterio.enums import Resampling
from shapely.geometry import Polygon
from numpy.lib.stride_tricks import as_strided as ast

import pandas as pd
import math

from collections import defaultdict
from copy import deepcopy
import pickle
import shutil

import time
import datetime

# from skimage.filters import median
# from skimage.morphology import square
from skimage.io import imsave, imread
from skimage.measure import label, regionprops
from skimage.segmentation import watershed
from skimage.transform import resize
from skimage.filters import threshold_otsu, gaussian
from skimage.morphology import remove_small_holes, remove_small_objects

from skimage.transform import PiecewiseAffineTransform

import matplotlib.pyplot as plt

import psutil
import json

import logging

from tqdm import tqdm as _tqdm

import subprocess

# from funcs_pyhum_correct import doPyhumCorrections


# =========================================================
def tqdm(*args, **kwargs):
    '''
    Shared tqdm wrapper so CLI progress bars stay readable in the GUI console.
    Use PINGMAPPER_TQDM_NCOLS to override the default width when needed.
    '''
    if 'ncols' not in kwargs:
        try:
            kwargs['ncols'] = int(os.environ.get('PINGMAPPER_TQDM_NCOLS', '80'))
        except (TypeError, ValueError):
            kwargs['ncols'] = 80
    return _tqdm(*args, **kwargs)


# =========================================================
def adaptive_smooth_filter(filt, n_pings, min_intervals=6):
    '''
    Cap the control point spacing (`filt`, in pings) so a short track keeps at
    least `min_intervals` spline intervals. Prevents over-smoothing (and spline
    overshoot) when a transect is only a few multiples of `filt` long.
    '''
    filt = int(filt)
    if filt <= 1:
        return 1
    return int(max(1, min(filt, int(n_pings) // int(min_intervals))))


def safe_n_jobs(task_count, thread_count=0):
    '''
    Resolve a valid joblib n_jobs value from task count and user thread setting.
    Always returns at least 1 to avoid joblib ValueError on n_jobs == 0.
    '''
    try:
        task_count = int(task_count)
    except Exception:
        task_count = 0

    try:
        thread_count = int(thread_count)
    except Exception:
        thread_count = 0

    if thread_count <= 0:
        thread_count = cpu_count()

    if thread_count < 1:
        thread_count = 1

    if task_count < 1:
        return 1

    return int(min(task_count, thread_count))


# =========================================================
def quiet_tensorflow_warnings():
    '''
    Reduce TensorFlow/absl informational and warning output.
    Safe to call even if TensorFlow is not installed.
    '''
    os.environ['TF_CPP_MIN_LOG_LEVEL'] = '3'
    os.environ['TF_ENABLE_ONEDNN_OPTS'] = '0'
    os.environ['AUTOGRAPH_VERBOSITY'] = '0'

    logging.getLogger('tensorflow').setLevel(logging.ERROR)
    logging.getLogger('absl').setLevel(logging.ERROR)

    try:
        import absl.logging as absl_logging
        absl_logging.set_verbosity(absl_logging.ERROR)
        absl_logging.set_stderrthreshold('error')
    except Exception:
        pass

    try:
        import tensorflow as tf
        tf.get_logger().setLevel('ERROR')
        try:
            tf.compat.v1.logging.set_verbosity(tf.compat.v1.logging.ERROR)
        except Exception:
            pass
        try:
            tf.autograph.set_verbosity(0)
        except Exception:
            pass
        try:
            # Suppress Keras per-batch/per-step progress bar output
            # (e.g. "1/1 [==============================] - 1s 1s/step")
            tf.keras.utils.disable_interactive_logging()
        except Exception:
            pass
    except Exception:
        pass


# =========================================================
@contextlib.contextmanager
def suppress_stdout_stderr():
    '''
    Context manager to suppress stdout/stderr noise from third-party imports.
    '''
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        yield


# =========================================================
def rescale( dat,
             mn,
             mx):
    '''
    rescales an input dat between mn and mx
    '''
    m = min(dat.flatten())
    M = max(dat.flatten())
    return (mx-mn)*(dat-m)/(M-m)+mn

# =========================================================
def convert_wgs_to_utm(lon, lat):
    """
    This function estimates UTM zone from geographic coordinates
    see https://stackoverflow.com/questions/40132542/get-a-cartesian-projection-accurate-around-a-lat-lng-pair
    """
    utm_band = str((np.floor((lon + 180) / 6 ) % 60) + 1)
    if len(utm_band) == 1:
        utm_band = '0'+utm_band
    if lat >= 0:
        epsg_code = '326' + utm_band
    else:
        epsg_code = '327' + utm_band
    return epsg_code

# =========================================================
def printUsage():
    '''
    Show computing resources used
    '''
    cpuPercent = round(psutil.cpu_percent(0.5), 1)
    ramPercent = round(psutil.virtual_memory()[2], 1)
    ramUsed = round(psutil.virtual_memory()[3]/1000000000, 1)

    print('\n\nCurrent CPU/RAM Usage:')
    print('________________________')
    print('{:<5s} | {:<5s} | {:<5s}'.format('CPU %', 'RAM %', 'RAM [GB]'))
    print('________________________')

    print('{:<5s} | {:<5s} | {:<5s}'.format(str(cpuPercent), str(ramPercent), str(ramUsed)))
    print('________________________\n\n')


    return

# =========================================================
def printProjectMode(p):
    if p == 0:
        print("\nPROJECT MODE {}: Creating new project.".format(str(p)))
    elif p == 1:
        print("\nPROJECT MODE {}: Deleting existing project (if it exists) and creating new project.".format(str(p)))
    elif p == 2:
        print("\nPROJECT MODE {}: Updating project (Any existing dataset flagged for export will be overwritten).".format(str(p)))
    
    else:
        print("\nABORTING: Invalid Project Mode!")
        print("Specify a valid project mode:")
        print("\tproject_mode = 0: Create new project (exits if project already exists).")
        print("\tproject_mode = 1: Deleting existing project (if it exists).")
        # print("\tproject_mode = 1: Update existing project (Any existing dataset flagged for export will be overwritten).")
        # print("\tproject_mode = 2: Mayhem mode - throw caution to the wind, delete existing project (if it exists) and carry on.\n\n")
        sys.exit()

# =========================================================
def projectMode_1_inval():
    print("\nABORTING: Project Already Exists!")
    print("\nEither select a different project name, or select from one of the following:")
    print("\tproject_mode = 1: Deleting existing project (if it exists).")
    # print("\tproject_mode = 1: Update existing project (Any existing dataset flagged for export will be overwritten).")
    # print("\tproject_mode = 2: Mayhem mode - throw caution to the wind, delete existing project (if it exists) and carry on.\n\n")
    sys.exit()

# =========================================================
def projectMode_2_inval():
    print("\nABORTING: Project Does Not Exist!")
    print("Set project mode to:")
    print("\tproject_mode = 0: Create new project.\n\n")
    sys.exit()

# =========================================================
def projectMode_2a_inval():
    print("\nABORTING: No Son Meta objects exist, unable to update project.")
    print("Specify a new project name (or delete existing project) and set project mode to:")
    print("\tproject_mode = 0: Create new project.\n\n")
    sys.exit()

# =========================================================
def error_noSubNpz():
    print("\nABORTING: No existing substrate npz files.")
    print("\tSet: pred_sub = 1\n\n")
    sys.exit()

# =========================================================
def error_noSubMap_poly():
    print("\nABORTING: No existing substrate map rasters.")
    print("\tUnable to export substrate map to shapefile.")
    print("\tSet: map_sub = True\n\n")
    sys.exit()

# =========================================================
def error_noSubMap_mosaic():
    print("\nABORTING: No existing substrate map rasters.")
    print("\tUnable to mosaic substrate maps.")
    print("\tSet: map_sub = True")
    print("\tOR")
    print("\tSet: map_mosaic = 0\n\n")
    sys.exit()

# =========================================================
class Logger(object):
    def __init__(self, logfilename):
        self.terminal = sys.stdout
        self.log = open(logfilename, "a")

    def write(self, message):
        self.terminal.write(message)
        self.log.write(message)

    def flush(self):
        pass

# =========================================================
def segmentationModelsExist(modelDir):
    """True only if the model folder was fully extracted (not just created)."""
    return os.path.isdir(modelDir) and any(
        f.endswith('.json')
        for _, _, files in os.walk(modelDir) for f in files
    )


def downloadSegmentationModelsv1_0(modelDir, retries=4):

    url = 'https://zenodo.org/records/10093642/files/PINGMapperv2.0_SegmentationModelsv1.0.zip?download=1'
    print('\n\nDownloading segmentation models (v1.0):\n{}'.format(url))

    # Start clean in case a previous attempt left a partial folder
    if os.path.exists(modelDir):
        shutil.rmtree(_long_path(modelDir), ignore_errors=True)
    os.makedirs(modelDir, exist_ok=True)

    filename = modelDir+'.zip'
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            with requests.get(url, allow_redirects=True, stream=True, timeout=(30, 120)) as r:
                r.raise_for_status()
                with open(filename, 'wb') as f:
                    for chunk in r.iter_content(chunk_size=1024*1024):
                        f.write(chunk)

            # Guard against error pages (e.g. 504) saved as the zip
            if not zipfile.is_zipfile(filename):
                raise RuntimeError('Downloaded file is not a valid zip archive.')

            # \\?\ prefix lets extraction exceed MAX_PATH on Windows without admin rights
            with zipfile.ZipFile(filename, 'r') as z_fp:
                z_fp.extractall(_long_path(modelDir))

            if not segmentationModelsExist(modelDir):
                raise RuntimeError('Models were not extracted correctly.')

            os.remove(filename)
            print('Model download success!')
            return
        except Exception as e:
            last_err = e
            print('Model download attempt {} of {} failed: {}'.format(attempt, retries, e))
            if os.path.exists(filename):
                os.remove(filename)
            if attempt < retries:
                time.sleep(5 * attempt)

    shutil.rmtree(_long_path(modelDir), ignore_errors=True)
    raise RuntimeError(
        'Unable to download segmentation models after {} attempts: {}\n'
        'Download manually from {} and extract to {}'.format(retries, last_err, url, modelDir)
    )


# =========================================================
def get_segmentation_model_dir():
    """
    Return the default local directory for segmentation models.
    Models are stored in a short path outside the environment to avoid deep
    paths that can break zip extraction on Windows. Set PINGMAPPER_MODEL_DIR to
    override. If the home folder is synced by OneDrive (which can lock files
    mid-extraction), a folder at the drive root is used instead.
    """
    override = os.environ.get('PINGMAPPER_MODEL_DIR')
    if override:
        return os.path.normpath(override)

    model_name = 'PINGMapperv2.0_SegmentationModelsv1.0'
    home_dir = os.path.expanduser('~')

    if os.name == 'nt' and 'onedrive' in home_dir.lower():
        drive = os.path.splitdrive(home_dir)[0] or 'C:'
        alt = os.path.join(drive + os.sep, '.pingmapper', 'models')
        try:
            os.makedirs(alt, exist_ok=True)
            print('Home folder is in OneDrive; storing models in {} instead.'.format(alt))
            return os.path.normpath(os.path.join(alt, model_name))
        except OSError:
            print('Warning: models will be stored in OneDrive and sync may interfere.')

    return os.path.normpath(os.path.join(home_dir, '.pingmapper', 'models', model_name))


def _long_path(path):
    """Return a \\\\?\\ prefixed absolute path on Windows; unchanged elsewhere."""
    if os.name != 'nt':
        return path
    path = os.path.abspath(path)
    if path.startswith('\\\\?\\'):
        return path
    if path.startswith('\\\\'):
        return '\\\\?\\UNC\\' + path[2:]
    return '\\\\?\\' + path


# # =========================================================
# def saveDefaultParams(values):

#     try:
#         projDir = os.path.join(values['proj'], values['projName'])
#     except:
#         projDir = os.path.join(values['proj'], values['prefix'])

#     try:
#         inDir = values['inDir']
#     except:
#         inDir = ''

#     try:
#         inFile = values['inFile']
#     except:
#         inFile = ''
    
#     params = {
#         'inDir':inDir,
#         'inFile':inFile,
#         'projDir':projDir,
#         'project_mode':int(values['project_mode']),
#         'tempC':float(values['tempC']),
#         'nchunk':int(values['nchunk']),
#         'cropRange':float(values['cropRange']),
#         'exportUnknown':values['exportUnknown'],
#         'fixNoDat':values['fixNoDat'],
#         'threadCnt':float(values['threadCnt']),
#         'max_heading_deviation':float(values['max_heading_deviation']),
#         'max_heading_distance':float(values['max_heading_distance']),
#         'min_speed':float(values['min_speed']),
#         'max_speed':float(values['max_speed']),
#         'filter_table':bool(values['filter_table']),
#         'aoi':values['aoi'],
#         'pix_res_son':float(values['pix_res_son']),
#         'pix_res_map':float(values['pix_res_map']),
#         'x_offset':float(values['x_offset']),
#         'y_offset':float(values['y_offset']),
#         'egn':values['egn'],
#         'egn_stretch':values['egn_stretch'],
#         'egn_stretch_factor':float(values['egn_stretch_factor']),
#         'wcp':values['wcp'],
#         'wcr':values['wcr'],
#         'wco':values['wco'],
#         'wcm':values['wcm'],
#         'sonogram_colorMap':values['sonogram_colorMap'],
#         'tileFile':values['tileFile'],
#         'spdCor':bool(values['spdCor']),
#         'maxCrop':values['maxCrop'],
#         'mask_shdw':bool(values['mask_shdw']),
#         'remShadow':values['remShadow'],
#         'detectDep':values['detectDep'],
#         'smthDep':values['smthDep'],
#         'adjDep':float(values['adjDep']),
#         'pltBedPick':values['pltBedPick'],
#         'rect_wcp':values['rect_wcp'],
#         'rect_wcr':values['rect_wcr'],
#         'rubberSheeting':values['rubberSheeting'],
#         'rectMethod':values['rectMethod'],
#         'rectInterpDist':int(values['rectInterpDist']),
#         'son_colorMap':values['son_colorMap'],
#         'pltSubClass':values['pltSubClass'],
#         'map_sub':values['map_sub'],
#         'export_poly':values['export_poly'],
#         'mosaic':values['mosaic'],
#         'map_mosaic':values['map_mosaic'],
#         'banklines':values['banklines'],
#         'coverage':values['coverage'],
#     }

#     json_object = json.dumps(params, indent=4)

#     user_params = os.path.join(SCRIPT_DIR, 'user_params.json')
#     with open(user_params, "w") as f:
#         f.write(json_object)

def saveDefaultParams(values, user_params=None):
    """
    Save provided values to user_params.json.
    Merge with any existing file and convert common numpy types to plain Python.
    """
    if user_params is None:
        user_params = os.path.join(SCRIPT_DIR, 'user_params.json')

    # load existing params if present
    if os.path.exists(user_params):
        with open(user_params, 'r', encoding='utf8') as f:
            existing = json.load(f)
    else:
        existing = {}

    def _sanitize(v):
        if isinstance(v, dict):
            return {k: _sanitize(val) for k, val in v.items()}
        if isinstance(v, (np.integer, np.int_, np.int64)):
            return int(v)
        if isinstance(v, (np.floating, np.float32, np.float32)):
            return float(v)
        if isinstance(v, (np.ndarray, list, tuple)):
            return [_sanitize(x) for x in v]
        try:
            json.dumps(v)
            return v
        except Exception:
            return str(v)

    sanitized = _sanitize(values)
    merged = existing.copy()
    merged.update(sanitized)

    with open(user_params, 'w', encoding='utf8') as f:
        json.dump(merged, f, indent=4, ensure_ascii=False)

def clip_table(csv):    

    if not os.path.exists(csv):
        df = pd.DataFrame(columns=['start_seconds', 'end_seconds'])
        df.to_csv(csv, index=False)

    if sys.platform == "win32":
        subprocess.run(['start', "{}".format(csv)], shell=True, check=True)
    elif sys.platform == "darwin":
        subprocess.run(['open', "{}".format(csv)], check=True)
    else:
        try:
            subprocess.run(['xdg-open', "{}".format(csv)], check=True)
        except:
            "WSL"
            # Convert the WSL path to a Windows-style path
            # Use -a for absolute path or -w for Windows path (can handle network shares)
            windows_path = subprocess.check_output(["wslpath", "-w", csv]).decode().strip()

            # Launch the file using the default Windows application
            subprocess.run(["explorer.exe", windows_path])

    df = pd.read_csv(csv)

    return df
    
# =========================================================
def unableToProcessError(logfilename):
    
    errorfilename = logfilename.replace('log_', 'error_')

    error_logger = logging.getLogger('error_logger')
    myhandler = logging.FileHandler(errorfilename)
    myhandler.setLevel(logging.DEBUG)
    error_logger.addHandler(myhandler)
    error_logger.exception("Error Thrown:")

    print("\n\n!!!!!!!!!!!!!!!!!\nAn Error Occured.\n\nPlease consult the logfile at:\n", errorfilename)
    
    handlers = error_logger.handlers[:]
    for handler in handlers:
        error_logger.removeHandler(handler)
        handler.close()


# =========================================================
class FastPiecewiseAffineTransform(PiecewiseAffineTransform):
    def __call__(self, coords):
        coords = np.asarray(coords)
        n = coords.shape[0]

        # Build per-simplex affine lookup once — shape (n_simplices, 3, 3), small.
        all_affines = np.array(
            [self.affines[i].params for i in range(len(self._tesselation.simplices))]
        )

        result = np.empty((n, 3), dtype=np.float32)

        # Process in batches to avoid large allocations in find_simplex and the
        # affine einsum, both of which scale with n_coords and can exceed several GiB.
        _BATCH = 500_000
        for start in range(0, n, _BATCH):
            end = min(start + _BATCH, n)
            batch_coords = coords[start:end]
            s = self._tesselation.find_simplex(batch_coords)
            pts = np.c_[batch_coords, np.ones(end - start)]
            batch_result = np.einsum("ij,ikj->ik", pts, all_affines[s])
            batch_result[s == -1] = -1
            result[start:end] = batch_result

        return result

