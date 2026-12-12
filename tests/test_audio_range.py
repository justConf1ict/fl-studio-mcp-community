import numpy as np
import pytest
import soundfile as sf

from fl_agent.audio import extract_audio_range


@pytest.mark.parametrize(("subtype", "dtype"), [("PCM_24", "int32"), ("FLOAT", "float32")])
def test_half_open_sample_accurate_crop(tmp_path, subtype, dtype):
    rate = 16000
    # Multiple I/O blocks; retain asymmetric stereo and distinct first and last samples.
    ramp = np.linspace(-1, .9, 80003)
    src, dest = tmp_path/"input.wav", tmp_path/"clip.wav"
    sf.write(src, np.stack([ramp,-ramp],axis=1), rate, subtype=subtype)
    start, end = 2, 79999
    result = extract_audio_range(str(src), str(dest), (start+.1)/rate, (end-.1)/rate)
    original, _ = sf.read(src,dtype=dtype)
    cropped, observed_rate = sf.read(dest,dtype=dtype)
    assert result["start_frame"] == start and result["end_frame_exclusive"] == end
    assert result["frames"] == end-start and observed_rate == rate and sf.info(dest).subtype==subtype
    np.testing.assert_array_equal(cropped, original[start:end])


def test_full_one_frame_invalid_ranges_and_no_overwrite(tmp_path):
    src, dest = tmp_path/"original.wav", tmp_path/"range.wav"
    sf.write(src, np.array([.125]), 8000,subtype="DOUBLE")
    for start,end in ((0,0),(-.01,.000125),(0,1.01/8000),(.01,0),(0,float("nan"))):
        with pytest.raises(ValueError):
            extract_audio_range(str(src),str(dest),start,end)
        assert not dest.exists()
    assert extract_audio_range(str(src),str(dest),0,1/8000)["frames"]==1
    previous = dest.read_bytes()
    with pytest.raises(FileExistsError):
        extract_audio_range(str(src),str(dest),0,1/8000)
    assert dest.read_bytes() == previous
