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

import sys, os

# Add 'pingmapper' to the path, may not need after pypi package...
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PACKAGE_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.append(PACKAGE_DIR)

# # For Debug
# from funcs_common import *
# from class_rectObj import rectObj

from pingmapper.funcs_common import *
from pingmapper.class_rectObj import rectObj


def _is_sidescan_beam(beam_name):
    beam_name = str(beam_name)
    return beam_name.startswith('ss_port') or beam_name.startswith('ss_star')


# =========================================================
def smoothTrackline(projDir='', x_offset='', y_offset='', nchunk ='', cog=True, threadCnt='', trk_smooth=0.5):

    ############
    # Parameters
    flip = False #Flip port/star
    filter = int(nchunk*0.1) #Filters trackline coordinates for smoothing
    filterRange = filter #int(nchunk*0.05) #Filters range extent coordinates for smoothing

    if cog:
        headingCol = 'cog'
    else:
        headingCol = 'heading'

    ####################################################
    # Check if sonObj pickle exists, append to metaFiles
    metaDir = os.path.join(projDir, "meta")
    if os.path.exists(metaDir):
        metaFiles = sorted(glob(metaDir+os.sep+"*.meta"))

        if len(metaFiles) == 0:
            projectMode_2a_inval()

    else:
        projectMode_2a_inval()
    del metaDir

    #############################################
    # Create a rectObj instance from pickle files
    rectObjs = []
    for meta in metaFiles:
        son = rectObj(meta) # Initialize rectObj()
        rectObjs.append(son) # Store rectObj() in rectObjs[]
    del meta, metaFiles

    #####################################
    # Determine which sonObj is port/star
    portstar = []
    for son in rectObjs:
        beam = son.beamName
        if _is_sidescan_beam(beam):
            portstar.append(son)
        else:
            pass # Don't add non-port/star objects since they can't be rectified
    del son, beam, rectObjs

    if len(portstar) == 0:
        raise ValueError(
            "No side-scan channels found for rectification. Expected beam names like "
            "ss_port/ss_star (including suffixed variants such as ss_port_low)."
        )

    #############################################
    # Determine if smoothed trackline was created
    if hasattr(portstar[0], 'smthTrkFile'):
        smthTrk = False
    else:
        smthTrk = True

    ############################################################################
    # Smooth GPS trackpoint coordinates                                        #
    ############################################################################

    if smthTrk:
        #####################
        #####################
        # Smoothing Trackline
        # Tool:
        # https://docs.scipy.org/doc/scipy-0.14.0/reference/tutorial/interpolate.html#spline-interpolation
        # Adapted from:
        # https://github.com/remisalmon/gpx_interpolate
        start_time = time.time()
        print("\nSmoothing trackline...")

        # As side scan beams use same transducer/gps coords, we will smooth one
        ## beam's trackline and use for both. Use the beam with the most sonar records.
        maxRec = 0 # Stores index of recording w/ most sonar records.
        maxLen = 0 # Stores length of ping
        for i, son in enumerate(portstar):
            son._loadSonMeta() # Load ping metadata
            sonLen = len(son.sonMetaDF) # Number of sonar records
            if sonLen > maxLen:
                maxLen = sonLen
                maxRec = i

        # Now we will smooth using sonar beam w/ most records.
        son0 = portstar[maxRec]
        sonDF = son0.sonMetaDF # Get ping metadata
        # sDF = son._interpTrack(df=sonDF, dropDup=True, filt=filter, deg=3) # Smooth trackline and reinterpolate trackpoints along spline
        sDF = pd.DataFrame()
        transect_dropped = []

        for name, group in sonDF.groupby('transect'):

            # # Set filter by length of group instead of chunk length
            # filter = int(len(group) * 0.1)
            # if filter > nchunk*0.1:
            #     filter = int(nchunk*0.1)

            # print('\n\n\ntransect:', name, 'filter:', filter)
            # Snapshot raw coordinates before _interpTrack() may drop duplicates
            # in-place, so we can validate/repair the smoothed output below.
            raw_lon = group['lon'].copy()
            raw_lat = group['lat'].copy()

            # Short transects get a finer control point spacing
            smoothed = son._interpTrack(df=group, dropDup=True, filt=0, deg=3, smooth_m=float(trk_smooth))

            # smooth trackline fit
            # if smoothed is not None:
            if len(smoothed.columns) > 4:
                # Guard against cubic spline overshoot (Runge's phenomenon) across
                # long or gappy transects (e.g. gaps left by time/speed/coord
                # outlier filters). Fall back to the raw GPS fix for any ping
                # whose smoothed position was displaced further than the
                # transect's own spatial extent would allow.
                raw_e, raw_n = son.trans(raw_lon.to_numpy(), raw_lat.to_numpy())
                raw_e = pd.Series(raw_e, index=raw_lon.index).reindex(smoothed.index).to_numpy()
                raw_n = pd.Series(raw_n, index=raw_lat.index).reindex(smoothed.index).to_numpy()

                smth_e, smth_n = son.trans(smoothed['lons'].to_numpy(), smoothed['lats'].to_numpy())

                dist = np.hypot(smth_e - raw_e, smth_n - raw_n)
                span = np.hypot(np.nanmax(raw_e) - np.nanmin(raw_e), np.nanmax(raw_n) - np.nanmin(raw_n))
                max_allowed = max(span, 50.0) * 2.0

                bad = np.isfinite(dist) & (dist > max_allowed)
                n_bad = int(np.sum(bad))
                if n_bad > 0:
                    print(f"\n  smoothTrackline: corrected {n_bad} spline-overshoot trackline point(s) in transect {name}.")
                    fix_lon = pd.Series(raw_lon.to_numpy(), index=raw_lon.index).reindex(smoothed.index).to_numpy()
                    fix_lat = pd.Series(raw_lat.to_numpy(), index=raw_lat.index).reindex(smoothed.index).to_numpy()
                    smoothed.loc[bad, 'lons'] = fix_lon[bad]
                    smoothed.loc[bad, 'lats'] = fix_lat[bad]
                    if 'utm_es' in smoothed.columns and 'utm_ns' in smoothed.columns:
                        e_fix, n_fix = son.trans(smoothed.loc[bad, 'lons'].to_numpy(), smoothed.loc[bad, 'lats'].to_numpy())
                        smoothed.loc[bad, 'utm_es'] = e_fix
                        smoothed.loc[bad, 'utm_ns'] = n_fix

                smoothed['transect'] = int(name)
                sDF = pd.concat([sDF, smoothed], ignore_index=False)

            # Smooth trackline not fit. Need to remove transect from df
            else:
                # sonDF = sonDF.drop(group.get_group(group).index)
                # sonDF = sonDF.drop(group.index)
                sonDF = sonDF[sonDF['transect'] != name]
                transect_dropped.append(name)

            del smoothed


        # Save sonDF
        if len(transect_dropped) > 0:

            # Reassign chunk, save sonDF, update sDF (chunk/transect)
            # son0._reassignChunks(sonDF)
            # son0._loadSonMeta()
            # sonDF = son0.sonMetaDF

            c = 0
            t = 0
            for name, group in sonDF.groupby('transect'):
                for n, g in group.groupby('chunk_id'):
                    # sonDF.loc[sonDF['chunk_id'] == n]
                    sonDF.loc[sonDF['chunk_id'] == n, 'chunk_id'] = c
                    sonDF.loc[sonDF['transect'] == name, 'transect'] = t
                    c += 1
                t+=1

            sDF['chunk_id'] = sonDF['chunk_id']
            sDF['transect'] = sonDF['transect']
            # sDF['pixM'] = sonDF['pixM'] # Add pixel size to smoothed trackline coordinates

            sDF.reset_index(inplace=True)

            # Save sonDF
            son0._saveSonMetaCSV(sonDF)

            # print(len(sDF))
            # print(sDF)
            # print(len(sonDF))
            # print(sonDF)
            # sys.exit()

            # Update other son object
            if maxRec == 0:
                son1 = portstar[1]
            else:
                son1 = portstar[0]
            
            # Get son metadata
            son1._loadSonMeta()
            sonDF = son1.sonMetaDF

            # for name, group in sonDF.groupby('transect'):
            #     if name in transect_dropped:
            #         # sonDF = sonDF.drop(group.get_group(group).index)
            #         # sonDF = sonDF.drop(group.index)
            #         sonDF = sonDF[sonDF['transect'] != name]

            for name in transect_dropped:
                sonDF = sonDF[sonDF['transect'] != name]

            c = 0
            t = 0
            for name, group in sonDF.groupby('transect'):
                for n, g in group.groupby('chunk_id'):
                    # sonDF.loc[sonDF['chunk_id'] == n]
                    sonDF.loc[sonDF['chunk_id'] == n, 'chunk_id'] = c
                    sonDF.loc[sonDF['transect'] == name, 'transect'] = t
                    c += 1
                t+=1

            # Save sonDF
            son1._saveSonMetaCSV(sonDF)

        del sonDF

        ####################################
        ####################################
        # To remove gap between sonar tiles:
        # For chunk > 0, use coords from previous chunks second to last ping
        # and assign as current chunk's first ping coords

        chunks = pd.unique(sDF['chunk_id'])
        transects = pd.unique(sDF['transect'])

        if len(chunks) > 1:
            i = 1
            t = 0
            max_chunk = int(max(chunks))

            while i <= max_chunk:
                cur_chunk = sDF[sDF['chunk_id'] == i]
                if cur_chunk.empty:
                    i += 1
                    continue

                cur_row = cur_chunk.iloc[[0]]
                cur_transect = cur_row['transect'].values[0]
                cur_idx = cur_row.index[0]

                if cur_transect == t:
                    prev_chunk = sDF[sDF['chunk_id'] == i - 1]
                    if not prev_chunk.empty:
                        # Prefer second-to-last row, but fall back to last row
                        # when very small datasets have only one ping in chunk.
                        if len(prev_chunk) >= 2:
                            last_row = prev_chunk.iloc[-2]
                        else:
                            last_row = prev_chunk.iloc[-1]

                        sDF.at[cur_idx, "lons"] = float(last_row["lons"])
                        sDF.at[cur_idx, "lats"] = float(last_row["lats"])
                        sDF.at[cur_idx, "utm_es"] = float(last_row["utm_es"])
                        sDF.at[cur_idx, "utm_ns"] = float(last_row["utm_ns"])
                        sDF.at[cur_idx, "cog"] = float(last_row["cog"])
                        sDF.at[cur_idx, "instr_heading"] = float(last_row["instr_heading"])
                else:
                    t += 1

                i += 1

        son0.smthTrk = sDF # Store smoothed trackline coordinates in rectObj.
        
        # Do positional correction
        if x_offset != 0.0 or y_offset != 0.0:
            son0._applyPosOffset(x_offset, y_offset)

        # Update all other side-scan channels with smoothed coordinates
        for i, son1 in enumerate(portstar):
            if i == maxRec:
                continue

            sDF = son0.smthTrk.copy() # Make copy of smoothed trackline coordinates
            son1._loadSonMeta() # Load ping metadata
            df = son1.sonMetaDF
            sDF['chunk_id'] = df['chunk_id'] # Update chunk_id for smoothed coordinates
            sDF['record_num'] = df['record_num'] # Update record_num for smoothed coordinates
            # sDF['pixM'] = df['pixM']
            son1.smthTrk = sDF # Store smoothed trackline coordinates in rectObj

            del sDF, df

        del son0

        # Save smoothed trackline coordinates to file
        csvNames = {}
        for son in portstar:
            outCSV = os.path.join(son.metaDir, "Trackline_Smth_"+son.beamName+".csv")
            son.smthTrk.to_csv(outCSV, index=False, float_format='%.14f')
            son.smthTrkFile = outCSV
            csvNames[son.beamName] = outCSV
            son._cleanup()
        del son, outCSV
        print("Done!")
        print("Time (s):", round(time.time() - start_time, ndigits=1))
        gc.collect()
        printUsage()

        ############################################################################
        # Calculate range extent coordinates                                       #
        ############################################################################
        # cog=True

        start_time = time.time()
        if cog:
            print("\nCalculating, smoothing, and interpolating range extent coordinates...")
        else:
            print("\nCalculating range extent coordinates from vessel heading...")
        Parallel(n_jobs=safe_n_jobs(len(portstar), threadCnt), verbose=10)(delayed(son._getRangeCoords)(flip, filterRange, cog) for son in portstar)
        print("Done!")
        print("Time (s):", round(time.time() - start_time, ndigits=1))
        gc.collect()
        printUsage()

        return csvNames

    else:
        print("\nUsing existing smoothed trackline.")